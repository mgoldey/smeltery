"""A campaign job's liveness: RUN_DIR/attestation/heartbeat.json (`attestation.heartbeat/1`, draft).

`state.json` says where a job is; it changes only on a transition, so a job hours into its measurement looks exactly
like a hung one. attestation-schema 0.3.0 adds a sidecar for that: `heartbeat.json`, written by the process doing the
work, read by `attest runs status` / `runs watch` as evidence (never a verdict) that the job is still moving. This
module writes it for smeltery's campaign jobs, from both backends, at the points where a run makes progress:

* `beat(out, scf=True)` from `calc_log.append_row`: every SCF line a plain run checkpoints (OUT/calcs.partial.jsonl) or
  a Temporal activity logs (OUT/calcs.jsonl). `step` is how many SCF lines this process has logged for the job.
* `beat(out)` from `reuse.RunStages`: every stage that completes (OUT/stages.partial.jsonl). `step` is unchanged.
* `beat(out, force=True)` when the job moves to running (`jobs.runner_main`, `temporal_run.begin_sync`).
* `stop(out)` when the process is done with the job (the local runner after the run, `temporal_run.settle_sync`):
  the file is removed if this process wrote it, so a finished job is not beating. A beat another worker wrote is left;
  `runs.status` only reads beats for jobs in flight.

A beat is written only for a campaign job (OUT/attestation/state.json exists and says `running`), so a plain
`smeltery run --out OUT` gains no file. It is throttled to one write per `INTERVAL_S` by the schema's
`HeartbeatWriter`, and never raises: without attestation-schema 0.3.0 (the `attestation` extra), on a read-only
directory or a full disk it does nothing. There is deliberately no timer thread: a beat comes from the run's own
progress, so an old beat means the run has not reached its next progress point (a long SCF, or a hang).

Writers are kept per run directory, so one Temporal worker running several campaigns beats each in its own file.
"""

from __future__ import annotations

import contextlib
import os
import threading
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from attestation_schema.heartbeat import HeartbeatWriter

#: Minimum spacing between two writes of one job's heartbeat.json (the schema's default).
INTERVAL_S = 15

_LOCK = threading.Lock()
_WRITERS: dict[Path, HeartbeatWriter] = {}
_STEPS: dict[Path, int] = {}


def _key(out: str | os.PathLike[str]) -> Path:
    return Path(out).resolve()


def _writer_for(out: Path) -> HeartbeatWriter | None:
    """This process's HeartbeatWriter for the campaign job in `out`, created on first use; None when `out` holds no
    running job or attestation-schema has no heartbeat (before 0.3.0, or not installed)."""
    w = _WRITERS.get(out)
    if w is not None:
        return w
    if not (out / "attestation" / "state.json").is_file():
        return None
    try:
        from attestation_schema.heartbeat import HeartbeatWriter
        from attestation_schema.state import read_state
    except ImportError:
        return None
    try:
        st = read_state(out)
    except Exception:  # noqa: BLE001 - an unreadable state.json is the backend's to report, not liveness's
        return None
    if st is None or st.state.value != "running":
        return None
    w = HeartbeatWriter(out, run_id=st.run_id, interval_s=INTERVAL_S)
    _WRITERS[out] = w
    _STEPS.setdefault(out, 0)
    return w


def beat(out: str | os.PathLike[str] | None, *, scf: bool = False, force: bool = False) -> bool:
    """Record progress of the campaign job in `out` and write a beat if one is due (or `force`). `scf`: one more SCF
    line was logged. Returns whether a beat was written. Never raises."""
    if out is None:
        return False
    try:
        key = _key(out)
        with _LOCK:
            w = _writer_for(key)
            if w is None:
                return False
            if scf:
                _STEPS[key] = _STEPS.get(key, 0) + 1
            return w.beat(_STEPS.get(key, 0), force=force)
    except Exception:  # noqa: BLE001 - liveness evidence must never fail the run
        return False


def stop(out: str | os.PathLike[str] | None) -> None:
    """This process is done with the job in `out`: remove its heartbeat (only if this process wrote it) and forget the
    writer. Never raises."""
    if out is None:
        return
    with contextlib.suppress(Exception):
        key = _key(out)
        with _LOCK:
            w = _WRITERS.pop(key, None)
            _STEPS.pop(key, None)
        if w is not None:
            w.stop()
