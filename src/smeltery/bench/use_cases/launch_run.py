from __future__ import annotations

import json
import os
import sys
import tomllib
from pathlib import Path

from smeltery.bench.ports.pipeline_store import PipelineFile
from smeltery.bench.ports.task_queue import DurableRuns
from smeltery.gui.pipeline import Pipeline
from smeltery.run_inputs import poses_key, staged_sha256, write_staged


def smeltery_command() -> list[str]:
    """`smeltery` from this interpreter's own install: the bench server's PATH need not include its venv, and a task
    that runs a different smeltery than the one that checked the pipeline would not be the run the user asked for."""
    script = Path(sys.executable).parent / "smeltery"
    return [str(script)] if script.is_file() else [sys.executable, "-m", "smeltery.cli"]


def uses_temporal(task_queue) -> bool:
    """The queue runs a launched run as a durable workflow (`DurableRuns`, the Temporal queue): it is launched with
    the queue's own `run_flags()` and no limits. The subprocess queue keeps the plain run, the default."""
    return isinstance(task_queue, DurableRuns)


#: A long run holds several times its per-calculation memory prediction: one was measured at ~11 GB resident against
#: a ~2 GB prediction after ~40 molecules. The run's cap is the prediction times this.
RUN_MEMORY_FACTOR = 6.0
#: Never cap a run below this: not all of its memory is the SCF (the interpreter, RDKit, docking).
MIN_RUN_MEMORY_GB = 4.0
#: Never cap it above this share of the host's RAM: past that the machine swaps, and a swapping run was measured
#: 29x slower than its peers, which is worse than being stopped.
HOST_RAM_SHARE = 0.8


def host_memory_gb() -> float | None:
    """`MemTotal` from /proc/meminfo in GB; None where it cannot be read."""
    try:
        with open("/proc/meminfo") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) / 1024 / 1024
    except (OSError, ValueError, IndexError):
        return None
    return None


def default_memory_limit_gb(per_calculation_gb: float | None, host_gb: float | None) -> float | None:
    """The memory cap a launched run gets: `per_calculation_gb` x RUN_MEMORY_FACTOR, at least MIN_RUN_MEMORY_GB,
    and never more than HOST_RAM_SHARE of the host. Without a prediction, the host cap alone; None when neither is
    known (no cap)."""
    cap = host_gb * HOST_RAM_SHARE if host_gb else None
    if per_calculation_gb is None:
        return cap
    want = max(MIN_RUN_MEMORY_GB, per_calculation_gb * RUN_MEMORY_FACTOR)
    return min(want, cap) if cap is not None else want


def predicted_memory_gb(text: str, base: Path, preview_dir: Path | None) -> float | None:
    """The per-calculation memory `smeltery run --plan` predicted for this config (`plan.json` `memory.estimate.
    total_gb` in `preview_dir`), or None: no preview, the model cannot say, or the preview was made for other poses
    (its `poses_key` differs from this config's)."""
    if preview_dir is None:
        return None
    try:
        plan = json.loads((Path(preview_dir) / "plan.json").read_text(encoding="utf-8"))
        if plan.get("status") != "ok" or plan.get("poses_key") != poses_key(tomllib.loads(text), base):
            return None
        total = ((plan.get("memory") or {}).get("estimate") or {}).get("total_gb")
    except (OSError, ValueError, AttributeError, tomllib.TOMLDecodeError):
        return None
    return float(total) if isinstance(total, (int, float)) and total > 0 else None


class LiveRunRefused(ValueError):
    """OUT holds a Temporal run that is still running (or whose server cannot say), or (in-process launch) a finished
    run record: nothing was written into it."""


class ResumeRefused(ValueError):
    """The directory cannot be resumed (it holds a finished run record, or no staged config): nothing was submitted."""


class RecomputeRefused(ValueError):
    """This run's stage cannot be rechecked (no record, no staged config, or the stage was never served from the
    store): nothing was submitted and nothing was written."""


def _lineage_flags(f: PipelineFile | None) -> list[str]:
    """`--from-pipeline` and `--from-run` for a run launched from the stored pipeline `f`; [] for None.

    Each value is `id:sha256`, the id saying which one and the hash saying which version of it: the pipeline's id
    with the config's hash as this launch read it, and the parent run's digest with its record's stamp. A pipeline
    built from no run contributes only the first.
    """
    if f is None or not f.pipeline_id:
        return []
    out = ["--from-pipeline", f"{f.pipeline_id}:{f.sha256}"]
    parent = f.parent_run or {}
    if digest := parent.get("input_digest"):
        stamp = parent.get("record_sha256")
        out += ["--from-run", f"{digest}:{stamp}" if stamp else str(digest)]
        if forked_at := parent.get("forked_at"):
            out += ["--forked-at", str(forked_at)]
        # A rebuild is a property of the fork, not of this run, so it travels with the parent and is recorded once.
        if rebuilt := parent.get("rebuilt_from_record"):
            out += ["--rebuilt-from-record", str(rebuilt)]
    return out


def campaign_of(config: Path) -> str | None:
    """The campaign name out of a staged config, for the task's name. Unreadable or absent is not an error: the
    task gets named after its directory instead, which is still the thing the user is looking for. A config names it
    `campaign = "..."`; a `[campaign]` table with a `name` is read too."""
    try:
        got = tomllib.loads(config.read_text(encoding="utf-8")).get("campaign")
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return None
    if isinstance(got, dict):
        got = got.get("name")
    return got if isinstance(got, str) and got else None


class LaunchRun:
    def __init__(self, task_queue, run_store, artifact_store, identity, clock, root: Path | str | None = None):
        self.root = Path(root) if root is not None else Path.cwd()  # the Bench root: where relative paths start
        self.task_queue = task_queue
        self.run_store = run_store
        self.artifact_store = artifact_store
        self.identity = identity
        self.clock = clock

    def run(
        self,
        pipeline: Pipeline,
        out: str | Path | None = None,
        out_dir: str | Path | None = None,
        *,
        command: list[str] | None = None,
        config_dir: Path | None = None,
        text: str | None = None,
        preview_dir: Path | None = None,
        timeout_s: float | None = None,
        lineage: PipelineFile | None = None,
    ):  # noqa: E501
        """Stage inputs into `out_dir`, write `out_dir/config.toml` and submit `smeltery run` on it. `text` is the
        config as the user wrote it (comments and all); given, it is what the run directory holds, with only the input
        paths rewritten to their staged copies. Without it the pipeline's compiled TOML is written.

        The run waits in `queued` for one of the queue's run slots (`capped`), and gets a memory cap from the
        pipeline's preview (`preview_dir/plan.json`, see `default_memory_limit_gb`) and the optional wall-clock
        `timeout_s`. Under Temporal neither is passed: the workflow's workers bound their own work.

        `lineage` is the stored pipeline this run was launched from. Given, the run is told its id and, if that
        pipeline was built from a finished run, that run, so the record can say where it came from
        (`smeltery.lineage`). The run cannot work this out for itself: it reads a staged copy of the config in its
        own OUT, and nothing in that copy says which pipeline the copy was made from."""
        if out_dir is None:
            out_dir = out if out is not None else Path("out")
        out_dir = Path(out_dir)
        # relative paths resolve against `config_dir` (the folder the config lives in, as `smeltery run` does);
        # None means the Bench root
        base = Path(config_dir) if config_dir is not None else self.root
        source = text if text is not None else pipeline.to_toml()
        temporal = command is None and uses_temporal(self.task_queue)
        self._guard(out_dir, source, base, temporal=temporal)
        # On BOTH backends. A record is named for its config's input digest, and the write that ends a run replaces
        # whatever is at that path, so launching into a directory that already holds one destroys it. The
        # in-process path refused this; the durable path did not, and a durable run would have overwritten a
        # finished record at the end of however long it took. A live run cannot be here: its marker would say so,
        # and `_guard` has already refused or cleared it.
        if command is None and (done := sorted(out_dir.glob("run-*.json"))):
            raise LiveRunRefused(f"{out_dir} already holds the run record {done[0].name}; pick another out folder")
        write_staged(source, base, out_dir)  # an unchanged config is not rewritten (a live run reads it)
        per_calc = None if uses_temporal(self.task_queue) else predicted_memory_gb(source, base, preview_dir)
        return self.task_queue.submit(
            f"run {pipeline.campaign}",
            list(command) if command is not None else self._command(out_dir) + _lineage_flags(lineage),
            cwd=str(out_dir.parent),
            note=f"user={self.identity.current()} time={self.clock.now().isoformat()}",
            capped=True,
            **self._limits(per_calc, timeout_s),
        )

    def resume(self, out_dir: str | Path) -> str:
        """Re-submit `smeltery run` on a run directory that stopped before it finished, on the directory's own staged
        `config.toml`; the run reuses the checkpoint in it. Returns the task id.

        `ResumeRefused` when the directory holds a run record (a finished result: overwriting it would destroy a
        conclusion someone may have cited) or no `config.toml` (nothing to re-run; inferring one would run different
        inputs under this directory's name). The run gets what a fresh launch gets, from the same code: the queue's
        run flags and the same memory ceiling. There is no pipeline preview to predict from, so the ceiling is the
        one a launch without a preview gets (the host share), and there is no wall-clock limit."""
        out_dir = Path(out_dir)
        if done := sorted(out_dir.glob("run-*.json")):
            raise ResumeRefused(
                f"{out_dir.name} already holds the run record {done[0].name}: it finished, so there is "
                "nothing to resume. Run the pipeline again to start a new round."
            )
        config = out_dir / "config.toml"
        if not config.is_file():
            raise ResumeRefused(f"{out_dir.name} holds no config.toml, so there is no staged run in it to resume")
        campaign = campaign_of(config)
        return self.task_queue.submit(
            f"run {campaign}" if campaign else f"resume {out_dir.name}",
            self._command(out_dir),
            cwd=str(out_dir.parent),
            note=f"resumed by user={self.identity.current()} time={self.clock.now().isoformat()}",
            capped=True,
            **self._limits(None, None),
        )

    def recompute(self, out_dir: str | Path, stage: str) -> tuple[str, Path]:
        """Re-run one stage of a finished run and leave the two side by side to compare. Returns (task id, the new
        run directory).

        This is the verification `--recompute` exists for: the stage runs rather than being served, its SCF legs run
        too, and the stored entry it is being checked against is left where it is. Compare
        `output_digest_timeless`, not `output_digest`: a calc log carries each SCF's `seconds`, so two identical
        measurements of one geometry never share a plain output digest.

        It launches into a NEW directory beside the original rather than resuming in place, for the same reason
        `resume` refuses a finished directory: the record under test is the thing being compared against, and a run
        that overwrote it would have verified nothing. The new directory is `<name>-recheck-<stage>`, staged from
        the original's own `config.toml` so the two runs read the same inputs and neither depends on the other's
        files.

        `RecomputeRefused`, with nothing submitted or written, when the directory holds no run record (there is no
        measurement to check), holds no staged `config.toml`, when its record says nothing about reuse (a run made
        without a store), when the record has no entry for `stage`, when that entry is not cacheable (it was
        recomputed every run in any case) or when the recheck directory already exists.
        """
        out_dir = Path(out_dir)
        if not sorted(out_dir.glob("run-*.json")):
            raise RecomputeRefused(
                f"{out_dir.name} holds no run record, so it has no finished measurement to check. "
                "Resume it to finish the run first."
            )
        config = out_dir / "config.toml"
        if not config.is_file():
            raise RecomputeRefused(f"{out_dir.name} holds no config.toml, so there is no staged run in it to re-run")
        self._recomputable(out_dir, stage)
        dest = out_dir.parent / f"{out_dir.name}-recheck-{stage}"
        if dest.exists():
            raise RecomputeRefused(
                f"{dest.name} already exists: that recheck has been started once. Read its record, or remove it."
            )
        write_staged(config.read_text(encoding="utf-8"), out_dir, dest)
        campaign = campaign_of(dest / "config.toml")
        name = f"recheck {stage} of {campaign}" if campaign else f"recheck {stage} of {out_dir.name}"
        tid = self.task_queue.submit(
            name,
            [*self._command(dest), "--recompute", stage],
            cwd=str(dest.parent),
            note=(
                f"recheck of {out_dir.name} stage={stage} by user={self.identity.current()} "
                f"time={self.clock.now().isoformat()}"
            ),
            capped=True,
            **self._limits(None, None),
        )
        return tid, dest

    def _recomputable(self, out_dir: Path, stage: str) -> None:
        """Raise `RecomputeRefused` unless this run's record holds a cacheable entry for `stage`.

        A stage the record never mentions cannot be checked against anything, and one marked not cacheable was
        recomputed every run already, so re-running it would compare a fresh number against another fresh number.
        """
        record = json.loads(sorted(out_dir.glob("run-*.json"))[0].read_text(encoding="utf-8"))
        reuse = record.get("results", {}).get("reuse")
        if not isinstance(reuse, dict):
            raise RecomputeRefused(
                f"{out_dir.name} was made without a stage store, so nothing of it is in the store to check against"
            )
        entries = {e.get("stage"): e for e in reuse.get("stages", []) if isinstance(e, dict)}
        if stage not in entries:
            named = ", ".join(sorted(k for k in entries if k)) or "none"
            raise RecomputeRefused(f"{out_dir.name} records no stage {stage!r}; it records: {named}")
        if not entries[stage].get("cacheable"):
            why = entries[stage].get("why") or "the record gives no reason"
            raise RecomputeRefused(
                f"stage {stage!r} is not cacheable in {out_dir.name}, so there is nothing stored "
                f"for it to be checked against: {why}"
            )

    def _command(self, out_dir: Path) -> list[str]:
        """`smeltery run OUT/config.toml --out OUT --stage-cache STORE`, plus the queue's flags when the run is a
        durable workflow.

        STORE is $SMELTERY_STAGE_CACHE when set, else the workspace's own store (`ROOT/.smeltery/stages`,
        smeltery.reuse). A Bench run therefore reuses every stage and molecule an earlier run in the workspace
        computed under the same code and inputs, and records what it reused: re-running a copied example with only
        its cut changed takes seconds, not the hours its measurements took.

        On a durable run too: the workflow carries the store on its `RunInput` and its plan activity builds the
        stage bookkeeping with it, so such a run records `results.reuse` and can be served the measurement stage.
        Per-SCF reuse is not wired on that path yet; its legs run in their own activities."""
        flags = list(self.task_queue.run_flags()) if uses_temporal(self.task_queue) else []
        from smeltery.reuse import ENV, STORE_DIR

        store = os.environ.get(ENV) or str(self.root / STORE_DIR)
        cmd = [*smeltery_command(), "run", str(out_dir / "config.toml"), "--out", str(out_dir)]
        return [*cmd, "--stage-cache", store, *flags]

    def _limits(self, per_calculation_gb: float | None, timeout_s: float | None) -> dict:
        """What a launched run is submitted with: the memory ceiling (`default_memory_limit_gb`) and the wall-clock
        limit. None under a durable queue, whose workers bound their own work (it refuses both)."""
        if uses_temporal(self.task_queue):
            return {}
        return {
            "memory_limit_gb": default_memory_limit_gb(per_calculation_gb, host_memory_gb()),
            "timeout_s": timeout_s,
        }

    @staticmethod
    def _guard(out_dir: Path, text: str, base: Path, temporal: bool) -> None:
        """`smeltery run`'s own guard, before anything is written into OUT: a live Temporal run there is refused,
        unless this launch is `--temporal` with the same staged config (the CLI then attaches to it)."""
        from smeltery.temporal_run import guard_out

        why = guard_out(out_dir, lambda: staged_sha256(text, base), temporal)
        if why:
            raise LiveRunRefused(why)

    def execute(self, *a, **kw):
        return self.run(*a, **kw)
