"""Campaign jobs: attestation-schema's `JobBackend` contract over `smeltery run`, behind `SMELTERY_BACKEND`.

A job is one `smeltery run CONFIG --out RUN_DIR`, submitted and left to run: `submit` returns a handle at once and
`status`, `cancel` and `result` look at it later, from any process. Two backends, one contract
(tests/test_job_backends.py runs the same conformance suite against both):

local     (default) Bench's SQLite task queue and its detached per-task supervisors
          (`bench.adapters.task_queue.SubprocessTaskQueue`, under ROOT/.smeltery/bench/tasks): the job is a capped
          task running `python -m smeltery.jobs _run STORE JOB_ID`, so it shares Bench's launched-run slots
          (SMELTERY_MAX_RUNS) and shows in its task panel. No server; `smeltery worker` keeps the queue moving and
          settles jobs whose process died. Job metadata: ROOT/.smeltery/jobs/jobs.sqlite.
temporal  `temporal_run.CampaignRunWorkflow` (the `temporal` extra; what `smeltery run --temporal` runs), started
          without waiting; the job id is the workflow id. One activity per stage; the workflow itself moves state.json
          to running and settles it. A `smeltery worker` with SMELTERY_BACKEND=temporal runs it.

The run directory is the job's OUT, laid out per `attestation_schema.layout`:

    RUN_DIR/config.toml, inputs/ ...      the campaign config, staged (relative paths resolve against RUN_DIR)
    RUN_DIR/attestation/state.json        the job's state, owned by the backend (`attestation.state/1`, below)
    RUN_DIR/attestation/run.json          the core record, at every terminal state

**state.json** (`attestation.state/1`) is owned by attestation-schema since attestation 9fb7eed: its reader and writer,
the `flock` on `attestation/`, `transition`, `settle` (end a job exactly once) and `terminal_record` are
`attestation_schema.state`'s, and this module only calls them. `read_state` returns a frozen `StateFile`
(`st.state`, `st.history`, `st.status`, `st.started_at`, `st.to_dict()`); a malformed file raises `StateFormatError`
(a ValueError); an illegal transition raises `IllegalTransition` (`IllegalTransitionError`) and writes nothing. POSIX
only: without `flock` (Windows) every state write is refused (`StateLockUnavailableError`).

**Terminal records.** A complete run's record is the one `smeltery run` writes (`core_record`, through
`emit_core_record`), given the job's `run_id` (`smeltery run --run-id`, `RunInput.run_id` on Temporal) and with the
campaign config as `config`, so `settle` finds it is this job's. A failed or cancelled job gets the schema's minimal
record (`attestation_schema.state.terminal_record`, through `settle`): run_id, family, arm, config, times, the manifest
of whatever the run left, no metrics, and in `ext["smeltery.job"]` the `backend`, the `job_id` and
`stages_completed`: the stages the run logged as completed (OUT/stages.partial.jsonl, `smeltery.reuse`) with their
digests and whether each was reused, or null when the run left no stage log. Completed stages are already in the
workspace's stage store, so a resubmission reuses them; the stage that was interrupted is not. The job's message lives
in state.json only; a manifest refused for a symlink is said in that message. When a record already exists, the job's
terminal state follows the record's status (a cancel that races completion ends `complete`), so state.json and run.json
never disagree; a record that is not the job's (another run_id, family or config) ends it `failed`.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import io
import json
import os
import re
import sqlite3
import sys
import time
import tomllib
import uuid
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

try:
    import attestation_schema as _schema
    from attestation_schema.jobs import (
        TERMINAL,
        JobError,
        JobExistsError,
        JobHandle,
        JobNotFoundError,
        JobNotTerminalError,
        JobSpec,
        JobState,
        JobStatus,
    )
    from attestation_schema.record import CodeIdentity, Producer
    from attestation_schema.state import (
        IllegalTransitionError,
        StateFile,
        init_state,
        read_state,
        record_path,
        state_path,
        transition,
    )
    from attestation_schema.state import handle_in as _handle_in
    from attestation_schema.state import settle as _schema_settle
except ImportError:  # the `attestation` extra is not installed
    _schema = None

    class JobError(Exception):  # type: ignore[no-redef]
        """Stand-in so this module imports without the extra; nothing here can run without it."""


AVAILABLE = _schema is not None
NOT_INSTALLED = "campaign jobs need attestation-schema (the `attestation` extra)"
#: The `ext` namespace of a record this module writes (a failed or cancelled job's).
EXT = "smeltery.job"
#: Bench's task queue, shared: a campaign job is a launched run, and counts against the same slots.
TASKS_DIR = Path(".smeltery") / "bench" / "tasks"
JOBS_DIR = Path(".smeltery") / "jobs"
#: The runner's argv prefix; the backend appends STORE JOB_ID. Tests point it at a fake engine.
RUNNER = [sys.executable, "-m", "smeltery.jobs", "_run"]


if AVAILABLE:
    #: The schema's error, under the name this module has always raised (an illegal transition writes nothing).
    IllegalTransition = IllegalTransitionError


class BackendUnavailable(JobError):
    """The backend cannot be reached (the Temporal server is down) or is not installed."""


def _require() -> None:
    if not AVAILABLE:
        raise BackendUnavailable(NOT_INSTALLED)


def now() -> str:
    return _schema.format_timestamp(datetime.now(UTC))


# ---- state.json and settling (attestation_schema.state) --------------------------------------------------------


def _producer() -> Producer:
    from . import core_record

    return Producer("smeltery jobs", core_record.producer()["version"])


def _code(observer: bool) -> CodeIdentity:
    """`code` for a record this module writes: smeltery's identity on the dependency ladder (`core_record`'s own
    mapping). Written by a backend that only watched the run (`observer`), it is the backend's smeltery, so a
    VERIFIED identity is downgraded to inferred, and `evidence` says why."""
    from . import core_record
    from .record import smeltery_identity

    code = core_record._code(smeltery_identity(), core_record.producer()["version"])
    if observer:
        code["evidence"] = "the smeltery of the job backend that wrote this record; the run did not report its own" + (
            f" ({code['evidence']})" if code["evidence"] else ""
        )
        if code["provenance"] == "verified":
            code["provenance"] = "inferred"
    return CodeIdentity(**code)


def settle(
    run_dir: str | os.PathLike[str],
    spec: JobSpec,
    outcome: JobState,
    message: str | None,
    *,
    observer: bool,
    started_at: str | None = None,
    ended_at: str | None = None,
) -> StateFile:
    """End the job at `outcome`, exactly once (`attestation_schema.state.settle`), and return its state.

    What smeltery adds is what the schema cannot know: its producer and code identity, and `ext["smeltery.job"]` for
    a record written here (`backend`, `job_id`, and `stages_completed` from the run's stage log). A record already in
    the run directory decides the terminal state; otherwise `complete` without a record is `failed`. `started_at` /
    `ended_at`: the scheduler's times, when it has them (the Temporal backend's workflow history)."""
    from .reuse import read_progress

    st = read_state(run_dir)
    if st is None:
        raise JobNotFoundError(f"{state_path(run_dir)} does not exist")
    # the stages the run completed before it stopped, from its stage log (null: it left none, e.g. --temporal)
    ext = {EXT: {"backend": st.backend, "job_id": st.job_id, "stages_completed": read_progress(run_dir)}}
    return _schema_settle(
        run_dir,
        spec,
        outcome,
        message,
        producer=_producer(),
        code=_code(observer),
        ext=ext,
        started_at=started_at,
        ended_at=ended_at,
    )


def handle_in(run_dir: str | os.PathLike[str]) -> JobHandle:
    """The handle of the job in `run_dir`, from its state.json (the directory resolved, so a handle names one place)."""
    return _handle_in(Path(run_dir).resolve())


def _refuse_existing(run_dir: Path) -> None:
    for p in (state_path(run_dir), record_path(run_dir)):
        if p.exists():
            raise JobExistsError(f"{p} exists: {run_dir} already holds a run; submit into a new run directory")


# ---- specs ---------------------------------------------------------------------------------------------------------


#: An arm a submitter may name: a label, not a path or a sentence (it is a key readers group and compare runs by).
ARM = re.compile(r"^[A-Za-z0-9_.:-]+$")


def check_spec(spec: JobSpec) -> None:
    """What a smeltery campaign job can honestly be. The complete record is derived from the run by `core_record`,
    which names the family after the config's `campaign`, so a spec naming another family is refused.

    `arm` and `ext` ARE carried (the contract's 5.C.2/5.C.3: a backend that cannot hand them to its producer must
    refuse the spec, and both backends can: the local one passes them to the run as `--arm` / `--ext-json`, the
    Temporal one in the workflow's input (`RunInput.arm` / `.ext`) to its record stage, so the arm and the namespaces
    are in the record the FIRST time it is written, in every terminal state; the schema's own `terminal_record`
    already carries the spec's arm into a failed or cancelled record). smeltery has no arm of its own, so an arm is
    always the submitter's, and `ext` namespaces are the submitter's own: `smeltery` is the run's and is refused."""
    if not isinstance(spec.run_id, str) or not spec.run_id:
        raise ValueError("run_id must be a non-empty string")
    if not isinstance(spec.config, dict) or not isinstance(spec.config.get("campaign"), str):
        raise ValueError("config must be a campaign config (a table with `campaign`), as `smeltery run` reads it")
    if spec.family != spec.config["campaign"]:
        raise ValueError(f"family must be the config's campaign ({spec.config['campaign']!r}), got {spec.family!r}")
    if spec.arm is not None and not (isinstance(spec.arm, str) and ARM.match(spec.arm)):
        raise ValueError(
            f"arm must be None or a label matching {ARM.pattern} (a key runs are grouped by), got {spec.arm!r}"
        )
    if spec.ext:
        if not isinstance(spec.ext, dict):
            raise ValueError("ext must be a mapping of ext namespaces (ext.<namespace>)")
        for key, value in spec.ext.items():
            if not isinstance(key, str) or not key:
                raise ValueError("an ext namespace must be a non-empty name")
            if key == "smeltery":
                raise ValueError("ext cannot set the `smeltery` namespace: it is the run's own")
            if not isinstance(value, dict):
                raise ValueError(f"ext namespace {key!r} must map to an object")
        json.dumps(spec.ext)  # handed to the run as one JSON token: refused here, not at the end
    json.dumps(spec.config)  # stored and recorded as JSON: a TOML datetime is refused here, not at the end


def write_config(run_dir: Path, config: dict) -> Path:
    """RUN_DIR/config.toml for `config`; an existing file that already says the same is kept (comments and all)."""
    import tomlkit

    dest = run_dir / "config.toml"
    with contextlib.suppress(OSError, tomllib.TOMLDecodeError):
        if tomllib.loads(dest.read_text(encoding="utf-8")) == config:
            return dest
    run_dir.mkdir(parents=True, exist_ok=True)
    dest.write_text(tomlkit.dumps(config), encoding="utf-8")
    return dest


def campaign_spec(
    config: str | os.PathLike[str],
    run_dir: str | os.PathLike[str],
    run_id: str | None = None,
    *,
    arm: str | None = None,
    ext: dict | None = None,
):
    """A JobSpec for `smeltery run CONFIG --out RUN_DIR`: the config is staged into RUN_DIR first (its input files
    copied under RUN_DIR/inputs/, as `smeltery run --out` does), so the spec's config is self-contained. `run_id`
    names the run's records whoever writes them, and defaults to a fresh 12-hex name, not the input digest: that
    digest covers the built plan (structure prep, docking, the pocket, the tiers' tool versions), which submit does
    not build (docs/jobs.md, "run_id").

    `arm` and `ext` are the submitter's: both backends hand them to the run, so the record states them the first time
    it is written (`check_spec`, docs/jobs.md "arm and ext")."""
    _require()
    from .run_inputs import stage_config

    run_dir = Path(run_dir).resolve()
    _refuse_existing(run_dir)  # before staging: never rewrite a finished run's config
    staged, _ = stage_config(Path(config), run_dir)
    cfg = tomllib.loads(staged.read_text(encoding="utf-8"))
    return JobSpec(
        run_id=run_id or uuid.uuid4().hex[:12],
        family=cfg.get("campaign"),
        arm=arm,
        config=cfg,
        run_dir=str(run_dir),
        ext=dict(ext or {}),
    )


def _spec_from(row_spec: str, run_dir: str) -> JobSpec:
    d = json.loads(row_spec)
    return JobSpec(
        run_id=d["run_id"],
        family=d["family"],
        arm=d["arm"],
        config=d["config"],
        run_dir=run_dir,
        ext=dict(d.get("ext") or {}),  # .get: a job stored before arms and ext were carried has no key
    )


# ---- the local backend ---------------------------------------------------------------------------------------------

_STEPS = (
    "CREATE TABLE IF NOT EXISTS jobs (job_id TEXT PRIMARY KEY, task_id TEXT, run_dir TEXT NOT NULL, "
    "spec TEXT NOT NULL, created_at TEXT NOT NULL, settled INTEGER NOT NULL DEFAULT 0)",
)
_DONE = ("succeeded", "failed", "cancelled")


@dataclass(frozen=True)
class _Job:
    job_id: str
    task_id: str | None
    run_dir: Path
    spec: JobSpec


class LocalJobBackend:
    """Campaign jobs on Bench's SQLite task queue, each under its own detached supervisor (no server).

    The runner (`python -m smeltery.jobs _run`) moves the job to `running`, runs `smeltery run`, and settles it.
    What it cannot settle -- it was cancelled, killed, or its supervisor died -- this class settles when it next looks
    (`status`, `cancel`, `result`, or `reconcile`, which `smeltery worker` calls every few seconds)."""

    name = "local"

    def __init__(self, root: str | os.PathLike[str], *, max_runs: int = 1, runner: list[str] | None = None) -> None:
        _require()
        from .bench.adapters._sqlite import migrate, open_db
        from .bench.adapters.task_queue import SubprocessTaskQueue

        self.root = Path(root).expanduser().resolve()
        self.store = self.root / JOBS_DIR
        self.store.mkdir(parents=True, exist_ok=True)
        self.db = self.store / "jobs.sqlite"
        with open_db(self.db, wal=True) as con:
            migrate(con, _STEPS)
        self.queue = SubprocessTaskQueue(self.root / TASKS_DIR, max_concurrent_runs=max_runs)
        self.runner = list(runner or RUNNER)

    def _rows(self, where: str = "", args: tuple = ()) -> list[_Job]:
        from .bench.adapters._sqlite import open_db

        with open_db(self.db) as con:
            rows = con.execute(f"SELECT job_id, task_id, run_dir, spec FROM jobs {where}", args).fetchall()
        return [_Job(j, t, Path(d), _spec_from(s, d)) for j, t, d, s in rows]

    def _job(self, handle: JobHandle) -> _Job:
        if handle.backend != self.name:
            raise JobNotFoundError(f"{handle.job_id} is a {handle.backend} job, not a {self.name} one")
        found = self._rows("WHERE job_id=?", (handle.job_id,))
        if not found:
            raise JobNotFoundError(f"no local job {handle.job_id} under {self.root}")
        return found[0]

    def submit(self, spec: JobSpec) -> JobHandle:
        from .bench.adapters._sqlite import open_db

        check_spec(spec)
        run_dir = Path(spec.run_dir).resolve()
        _refuse_existing(run_dir)
        write_config(run_dir, spec.config)
        job_id = uuid.uuid4().hex[:12]
        stored = {
            "run_id": spec.run_id,
            "family": spec.family,
            "arm": spec.arm,
            "config": spec.config,
            "ext": dict(spec.ext or {}),
        }
        with open_db(self.db) as con:
            con.execute(
                "INSERT INTO jobs (job_id, run_dir, spec, created_at) VALUES (?,?,?,?)",
                (job_id, str(run_dir), json.dumps(stored), now()),
            )
        init_state(run_dir, run_id=spec.run_id, backend=self.name, job_id=job_id)
        handle = JobHandle(self.name, job_id, spec.run_id, str(run_dir))
        try:
            task_id = self.queue.submit(
                f"job {spec.run_id}",
                [*self.runner, str(self.store), job_id],
                note=f"campaign job {job_id}: smeltery run into {run_dir}",
                capped=True,
            )
        except (OSError, ValueError, sqlite3.Error) as e:  # the queue refused it: submitted -> failed, with a record
            settle(run_dir, spec, JobState.FAILED, f"the task queue refused the job: {e}", observer=True)
            return handle
        with open_db(self.db) as con:
            con.execute("UPDATE jobs SET task_id=? WHERE job_id=?", (task_id, job_id))
        return handle

    def _settle(self, job: _Job) -> StateFile:
        from .bench.adapters._sqlite import open_db

        st = read_state(job.run_dir)
        if st is None:
            raise JobNotFoundError(f"{state_path(job.run_dir)} is missing: the run directory was moved or removed")
        if st.state not in TERMINAL and job.task_id is not None:
            task = self.queue.get(job.task_id)  # fails a task whose supervisor died, and starts queued ones
            if task is None:
                st = settle(
                    job.run_dir, job.spec, JobState.FAILED, "the job's task is gone from the queue", observer=True
                )
            elif task.status in _DONE:
                outcome = JobState.CANCELLED if task.status == "cancelled" else JobState.FAILED
                if task.status == "succeeded":  # the runner exited 0 but did not settle: it settles complete itself
                    outcome = JobState.COMPLETE
                why = task.note if task.status != "succeeded" else None
                if task.status == "failed" and not why:
                    why = f"the job's process exited {task.returncode}" + _last_line(task.log_path)
                st = settle(job.run_dir, job.spec, outcome, why or None, observer=True)
        if st.state in TERMINAL:
            with open_db(self.db) as con:
                con.execute("UPDATE jobs SET settled=1 WHERE job_id=?", (job.job_id,))
        return st

    def status(self, handle: JobHandle) -> JobStatus:
        return self._settle(self._job(handle)).status

    def cancel(self, handle: JobHandle) -> JobStatus:
        job = self._job(handle)
        st = self._settle(job)
        if st.state in TERMINAL:
            return st.status
        if job.task_id is not None:
            # marks the task cancelled, then ends its process group (SIGTERM, SIGKILL after a grace) if it runs
            self.queue.cancel(job.task_id)
        return self._settle(job).status

    def result(self, handle: JobHandle):
        job = self._job(handle)
        st = self._settle(job)
        if st.state not in TERMINAL:
            raise JobNotTerminalError(f"job {handle.job_id} is {st.state.value}: it has no record yet")
        return _schema.read(job.run_dir)

    def reconcile(self) -> int:
        """Settle every unsettled job whose task has ended; returns how many are still live. `smeltery worker`."""
        live = 0
        for job in self._rows("WHERE settled=0"):
            try:
                st = self._settle(job)
            except (JobError, ValueError, OSError) as e:  # a run directory removed or damaged: say so, keep going
                print(f"smeltery worker: job {job.job_id}: {e}", file=sys.stderr)
                continue
            live += st.state not in TERMINAL
        return live

    def task_of(self, handle: JobHandle) -> dict | None:
        """The live task row behind a job ({id, status, pid, supervisor_pid}); None once it has ended."""
        job = self._job(handle)
        return next((t for t in self.queue.live_tasks() if t["id"] == job.task_id), None)


def _clip(line: str, limit: int = 300) -> str:
    """One error line, bounded, with BOTH ends kept.

    Several of smeltery's messages put the diagnosis first and the remedy last ("...use
    relax_unmapped=True"), so a plain `line[:limit]` reliably deletes the one part a reader acts on
    (issue #163). Truncating the middle keeps the message bounded and the remedy readable.
    """
    line = line.strip()
    if len(line) <= limit:
        return line
    head = (limit * 2) // 3
    tail = limit - head - 5  # the elided marker is 5 chars: " ... "
    return f"{line[:head].rstrip()} ... {line[-tail:].lstrip()}"


def _last_line(log_path: str) -> str:
    from .tasks import read_tail

    with contextlib.suppress(OSError):
        lines = [ln for ln in read_tail(log_path, 20).splitlines() if ln.strip()]
        if lines:
            return f": {_clip(lines[-1])}"
    return ""


class _Tail(io.TextIOBase):
    """A stream that passes everything through and keeps the last lines, for the failure message."""

    def __init__(self, inner, n: int = 20) -> None:
        self.inner, self.lines, self._part = inner, deque(maxlen=n), ""

    def write(self, s: str) -> int:
        self.inner.write(s)
        self._part += s
        *done, self._part = self._part.split("\n")
        self.lines.extend(ln for ln in done if ln.strip())
        return len(s)

    def flush(self) -> None:
        self.inner.flush()

    def last(self) -> str | None:
        tail = [*self.lines, self._part] if self._part.strip() else list(self.lines)
        return _clip(tail[-1]) if tail else None


def runner_main(argv: list[str]) -> int:
    """`python -m smeltery.jobs _run STORE JOB_ID`: one local job, in its supervisor's process group. Moves the job
    to running (a job cancelled before it started stops here), runs `smeltery run RUN_DIR/config.toml --out RUN_DIR`,
    and settles it: complete when the run exited 0 and wrote its core record, otherwise failed with the run's last
    error line. A kill skips the settle; the backend does it when it next looks."""
    store, job_id = Path(argv[0]), argv[1]
    with contextlib.closing(sqlite3.connect(store / "jobs.sqlite", timeout=30)) as con:
        row = con.execute("SELECT run_dir, spec FROM jobs WHERE job_id=?", (job_id,)).fetchone()
    if row is None:
        print(f"smeltery jobs: no job {job_id} in {store}", file=sys.stderr)
        return 2
    run_dir, spec = Path(row[0]), _spec_from(row[1], row[0])
    try:
        transition(run_dir, JobState.RUNNING)
    except IllegalTransition as e:  # cancelled (or settled) before it started: nothing runs
        print(f"smeltery jobs: not started: {e}", file=sys.stderr)
        return 1
    from . import liveness
    from .cli import main as smeltery_main

    # the job's heartbeat (smeltery.liveness): a first beat now; the run beats as it logs SCFs and stages
    liveness.beat(run_dir, force=True)

    tail = _Tail(sys.stderr)
    try:
        with contextlib.redirect_stderr(tail):
            # the workspace's stage store (ROOT/.smeltery/stages, beside the job store): an identical resubmission
            # reuses the stages an earlier job completed (smeltery.reuse)
            stage_cache = store.parent / "stages"
            # --run-id: the job's, so the run's complete record is this job's (settle fails one naming another)
            argv = [
                *("run", str(run_dir / "config.toml"), "--out", str(run_dir), "--stage-cache", str(stage_cache)),
                f"--run-id={spec.run_id}",  # one token: a run_id may start with "-"
            ]
            # --arm/--ext-json: the submitter's, so the complete record states them the FIRST time it is written;
            # a finished core record is never rewritten (its bytes are what other readers hash)
            if spec.arm is not None:
                argv.append(f"--arm={spec.arm}")
            if spec.ext:
                argv.append(f"--ext-json={json.dumps(spec.ext, sort_keys=True)}")
            rc = smeltery_main(argv)
    except Exception as e:  # noqa: BLE001 - any crash of the run is the job's failure, recorded, then re-raised
        liveness.stop(run_dir)
        settle(run_dir, spec, JobState.FAILED, f"smeltery run crashed: {type(e).__name__}: {e}"[:400], observer=False)
        raise
    liveness.stop(run_dir)  # the run is over: a settled job is not beating
    if rc == 0:
        settle(run_dir, spec, JobState.COMPLETE, None, observer=False)
    else:
        last = tail.last()
        settle(
            run_dir, spec, JobState.FAILED, f"smeltery run exited {rc}" + (f": {last}" if last else ""), observer=False
        )
    return rc


# ---- the Temporal backend ------------------------------------------------------------------------------------------


class TemporalJobBackend:
    """Campaign jobs as `CampaignRunWorkflow` executions (the `temporal` extra), started without waiting.

    The workflow is the one `smeltery run --temporal` runs: one activity per stage, the core record written by its
    record stage with the job's run_id, arm and ext. It writes the job's state itself (`campaign_begin` moves
    state.json to running, `campaign_settle` ends it and writes a failed or cancelled record), so the outcome is on
    disk without anyone asking. This class still mirrors the workflow into state.json when asked (`status`,
    `cancel`, `result`): the fallback for a terminated workflow or one of the old type (settle is exactly-once, so
    the two never disagree). `cancel` asks a running workflow to cancel -- the cancel reaches the running tier, whose
    SCF child is killed, and the workflow settles the job cancelled -- and terminates it only if it has not stopped
    within `cancel_grace_s` (or never started). A crashed worker does not fail a job here: Temporal retries its
    activities on the next worker."""

    name = "temporal"

    def __init__(
        self,
        address: str = "localhost:7233",
        namespace: str = "default",
        task_queue: str = "smeltery-pipeline",
        workers: int = 2,
        heartbeat_s: float = 180.0,
    ) -> None:
        _require()
        from .temporal_run import TEMPORAL_AVAILABLE

        if not TEMPORAL_AVAILABLE:
            raise BackendUnavailable("SMELTERY_BACKEND=temporal needs temporalio (the `temporal` extra)")
        self.address, self.namespace, self.task_queue = address, namespace, task_queue
        self.workers, self.heartbeat_s = workers, heartbeat_s
        #: How long `cancel` waits for a running workflow to stop its tier and settle before terminating it: the
        #: cancel reaches an activity at its next heartbeat (the SDK sends one at most every 0.8 x the timeout, and
        #: at least once a minute), plus a margin for the settle.
        self.cancel_grace_s = min(heartbeat_s, 60.0) + 10.0

    def _call(self, fn):
        from .temporal_run import connect

        async def go():
            try:
                client = await connect(self.address, self.namespace)
            except Exception as e:  # noqa: BLE001 - any connect failure is "the server is down"
                raise BackendUnavailable(f"the Temporal server at {self.address} cannot be reached: {e}") from e
            return await fn(client)

        return asyncio.run(go())

    def submit(self, spec: JobSpec) -> JobHandle:
        from . import temporal_run as tr
        from .run_inputs import stage_config

        check_spec(spec)
        run_dir = Path(spec.run_dir).resolve()
        _refuse_existing(run_dir)
        config, info = stage_config(write_config(run_dir, spec.config), run_dir, temporal=True)
        inp = tr.RunInput(
            str(config),
            str(run_dir),
            self.workers,
            info,
            heartbeat_s=self.heartbeat_s,
            config_sha=tr.sha256_file(config),
            run_id=spec.run_id,  # the record stage writes the complete record under the job's run_id ...
            arm=spec.arm,  # ... and the submitter's arm and ext, at its first write (as the local backend's run does)
            ext=dict(spec.ext) or None,
        )
        wid = tr.workflow_id(run_dir, config.read_text(encoding="utf-8"))
        # on disk, beside the config: whoever settles the job later (the workflow, or this class observing it)
        # rebuilds the job's spec with its arm and ext
        tr.write_job_file(run_dir, spec.arm, spec.ext)
        # submitted BEFORE the workflow can start: a worker's campaign_begin moves submitted -> running, and if it ran
        # first it found no job, so the run went submitted -> failed (or complete) with no running in its history
        init_state(run_dir, run_id=spec.run_id, backend=self.name, job_id=wid)

        async def start(client):
            from temporalio.exceptions import WorkflowAlreadyStartedError

            try:
                await client.start_workflow(tr.CampaignRunWorkflow.run, inp, id=wid, task_queue=self.task_queue)
            except WorkflowAlreadyStartedError as e:
                raise JobExistsError(f"workflow {wid} is already running in {run_dir}") from e
            return tr._host_of(client)

        try:
            host = self._call(start)
        except Exception:
            state_path(run_dir).unlink(missing_ok=True)  # no workflow started: the directory holds no job, as before
            raise
        marker = run_dir / tr.WORK_DIR / tr.MARKER  # what `smeltery run --out` checks before re-staging (guard_out)
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(
            json.dumps({"workflow_id": wid, "host": host, "task_queue": self.task_queue, "config_sha": inp.config_sha}),
            encoding="utf-8",
        )
        return JobHandle(self.name, wid, spec.run_id, str(run_dir))

    def _spec(self, handle: JobHandle, st: StateFile) -> JobSpec:
        from .temporal_run import read_job_file

        cfg = tomllib.loads((Path(handle.run_dir) / "config.toml").read_text(encoding="utf-8"))
        arm, ext = read_job_file(handle.run_dir)
        return JobSpec(st.run_id, cfg.get("campaign"), arm, cfg, handle.run_dir, ext=ext)

    def _state(self, handle: JobHandle) -> StateFile:
        if handle.backend != self.name:
            raise JobNotFoundError(f"{handle.job_id} is a {handle.backend} job, not a {self.name} one")
        st = read_state(handle.run_dir)
        if st is None or st.job_id != handle.job_id:
            raise JobNotFoundError(f"no temporal job {handle.job_id} in {handle.run_dir}")
        return st

    async def _observe(self, client, handle: JobHandle, st: StateFile) -> StateFile:
        """Mirror the workflow into state.json: running once a worker has taken it, terminal when it closed."""
        from temporalio.api.enums.v1 import EventType
        from temporalio.client import WorkflowExecutionStatus as S
        from temporalio.client import WorkflowFailureError
        from temporalio.service import RPCError, RPCStatusCode

        wf = client.get_workflow_handle(handle.job_id)
        try:
            desc = await wf.describe()
        except RPCError as e:
            if e.status == RPCStatusCode.NOT_FOUND:
                gone = "the workflow is gone from the Temporal server (its history expired, or it never started)"
                return settle(handle.run_dir, self._spec(handle, st), JobState.FAILED, gone, observer=True)
            raise
        began = None
        async for ev in wf.fetch_history_events():
            if ev.event_type == EventType.EVENT_TYPE_WORKFLOW_TASK_STARTED:
                began = _schema.format_timestamp(ev.event_time.ToDatetime(tzinfo=UTC))
                break
        if desc.status == S.RUNNING:
            if began and st.state is JobState.SUBMITTED:
                with contextlib.suppress(IllegalTransition):  # settled by another observer meanwhile
                    st = transition(handle.run_dir, JobState.RUNNING, None, at=began)
            return st
        if desc.status == S.COMPLETED:
            outcome, why = JobState.COMPLETE, None
        elif desc.status in (S.TERMINATED, S.CANCELED):
            outcome, why = JobState.CANCELLED, f"the workflow was {desc.status.name.lower()}"
        else:  # FAILED, TIMED_OUT, CONTINUED_AS_NEW (the pipeline never continues as new)
            outcome, why = JobState.FAILED, f"the workflow {desc.status.name.lower()}"
            try:
                await wf.result()
            except WorkflowFailureError as e:
                cause = e.cause
                while getattr(cause, "cause", None) is not None:
                    cause = cause.cause
                why = f"{why}: {cause or e}"[:400]
            except Exception:  # noqa: BLE001 - the status is known; the message is a courtesy
                pass
        # the scheduler's own times: when a worker first took the workflow, and when it closed (not this observation)
        closed = _schema.format_timestamp(desc.close_time) if desc.close_time is not None else None
        st = settle(
            handle.run_dir, self._spec(handle, st), outcome, why, observer=True, started_at=began, ended_at=closed
        )
        if st.state in TERMINAL:
            from .temporal_run import clear_marker, sha256_file

            with contextlib.suppress(OSError):
                clear_marker(handle.run_dir, sha256_file(Path(handle.run_dir) / "config.toml"))
        return st

    def status(self, handle: JobHandle) -> JobStatus:
        st = self._state(handle)
        if st.state in TERMINAL:
            return st.status
        return self._call(lambda c: self._observe(c, handle, st)).status

    def cancel(self, handle: JobHandle) -> JobStatus:
        st = self._state(handle)
        if st.state in TERMINAL:
            return st.status

        async def go(client):
            from temporalio.client import WorkflowExecutionStatus
            from temporalio.service import RPCError

            wf = client.get_workflow_handle(handle.job_id)
            now = read_state(handle.run_dir) or st
            if now.state is JobState.RUNNING:
                # a worker runs it: ask the workflow to cancel, so the cancel reaches the running tier (its SCF
                # child is killed before the activity reports cancelled) and the workflow settles the job itself
                with contextlib.suppress(RPCError):
                    await wf.cancel()
                deadline = time.monotonic() + self.cancel_grace_s
                while time.monotonic() < deadline:
                    try:
                        if (await wf.describe()).status != WorkflowExecutionStatus.RUNNING:
                            break
                    except RPCError:
                        break
                    await asyncio.sleep(0.25)
            # never started (nothing to propagate to), or it did not stop within the grace: end it here
            with contextlib.suppress(RPCError):  # already closed: the observation below says how it ended
                await wf.terminate(reason="cancelled through smeltery jobs")
            return await self._observe(client, handle, st)

        return self._call(go).status

    def result(self, handle: JobHandle):
        s = self.status(handle)
        if s.state not in TERMINAL:
            raise JobNotTerminalError(f"job {handle.job_id} is {s.state.value}: it has no record yet")
        return _schema.read(handle.run_dir)


# ---- selection and the CLI -----------------------------------------------------------------------------------------


def backend_for(settings, root: str | os.PathLike[str] | None = None, name: str | None = None):
    """The backend `settings` select (or `name`, the one a state.json names). `root`: the local backend's workspace."""
    name = name or settings.backend
    if name == "temporal":
        return TemporalJobBackend(
            settings.temporal_address, settings.namespace, settings.pipeline_queue, settings.workers
        )
    if name != "local":
        raise JobNotFoundError(f"no job backend {name!r}")
    if root is None:
        if settings.root:
            root = settings.root
        else:
            try:
                from .bench.adapters.workspace_root import default_root
            except ImportError as e:  # the bench extra names the default; without it, say where
                raise BackendUnavailable("give the workspace: --root ROOT or SMELTERY_ROOT") from e
            root = default_root()
    return LocalJobBackend(root, max_runs=settings.max_runs)


def _parser(command: str, description: str) -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog=f"smeltery {command}", description=description)
    ap.add_argument("--root", default=None, help="local: the workspace holding the job queue; env SMELTERY_ROOT")
    ap.add_argument("--max-runs", dest="max_runs", default=None, help="local: runs at once; env SMELTERY_MAX_RUNS")
    ap.add_argument("--temporal-address", dest="temporal_address", default=None, help="env SMELTERY_TEMPORAL_ADDRESS")
    ap.add_argument("--namespace", default=None, help="env SMELTERY_TEMPORAL_NAMESPACE")
    ap.add_argument("--pipeline-queue", dest="pipeline_queue", default=None, help="env SMELTERY_PIPELINE_QUEUE")
    ap.add_argument("--workers", default=None, help="temporal: scores run at once; env SMELTERY_WORKERS")
    return ap


def _settings(args: argparse.Namespace, env: Mapping[str, str], **extra: object):
    from .settings import resolve

    flags = {
        k: getattr(args, k)
        for k in ("root", "max_runs", "temporal_address", "namespace", "pipeline_queue", "workers")
        if hasattr(args, k)
    }
    return resolve(env, **flags, **extra)


def _cli(command: str, argv: list[str] | None, env: Mapping[str, str] | None) -> int:
    from .settings import SettingsError

    env = os.environ if env is None else env
    if command == "submit":
        ap = _parser("submit", "Submit `smeltery run CONFIG --out RUN_DIR` as a job and return at once.")
        ap.add_argument("config", type=Path)
        ap.add_argument("--out", type=Path, required=True, help="the job's run directory (a new one per job)")
        ap.add_argument("--run-id", dest="run_id", default=None, help="the job's run_id (default: a fresh name)")
        ap.add_argument("--backend", default=None, help="local (default) or temporal; env SMELTERY_BACKEND")
    else:
        ap = _parser(command, f"{command.capitalize()} the job in RUN_DIR (its backend is named in state.json).")
        ap.add_argument("run_dir", type=Path)
        ap.add_argument("--json", action="store_true", help="print state.json instead of a line")
    args = ap.parse_args(argv)
    if not AVAILABLE:
        print(f"smeltery {command}: {NOT_INSTALLED}", file=sys.stderr)
        return 2
    try:
        s = _settings(args, env, **({"backend": args.backend} if command == "submit" else {}))
        if command == "submit":
            backend = backend_for(s)
            h = backend.submit(campaign_spec(args.config, args.out, args.run_id))
            print(f"submitted {h.backend} job {h.job_id} (run_id {h.run_id})\nrun dir: {h.run_dir}")
            return 0
        h = handle_in(args.run_dir)
        backend = backend_for(s, name=h.backend)
        if command == "status":
            status = backend.status(h)
        elif command == "cancel":
            status = backend.cancel(h)
        else:
            try:
                rec = backend.result(h)
            except JobNotTerminalError as e:
                print(f"smeltery result: {e}", file=sys.stderr)
                return 3
            print(f"{rec.status}\n{record_path(h.run_dir)}")
            return 0 if rec.status == JobState.COMPLETE.value else 1
        if args.json:
            print(json.dumps(read_state(h.run_dir).to_dict(), indent=2, sort_keys=True))
        else:
            print(f"{status.state.value} {status.updated_at}" + (f" {status.message}" if status.message else ""))
            from .reuse import stage_lines

            for line in stage_lines(h.run_dir):
                print(line)
        return 0
    except (SettingsError, JobError, ValueError, OSError) as e:
        print(f"smeltery {command}: {e}", file=sys.stderr)
        return 2


def submit_main(argv: list[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    """`smeltery submit CONFIG --out RUN_DIR`: 0 submitted, 2 refused (an existing run, a bad setting)."""
    return _cli("submit", argv, env)


def status_main(argv: list[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    """`smeltery status RUN_DIR`: the job's state, when it last changed, and why."""
    return _cli("status", argv, env)


def cancel_main(argv: list[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    """`smeltery cancel RUN_DIR`: idempotent; a finished job's status comes back unchanged."""
    return _cli("cancel", argv, env)


def result_main(argv: list[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    """`smeltery result RUN_DIR`: the record's status and path; 0 complete, 1 failed/cancelled, 3 not finished."""
    return _cli("result", argv, env)


if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] == "_run":
    sys.exit(runner_main(sys.argv[2:]))
