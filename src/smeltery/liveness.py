"""A campaign job's liveness: `RUN_DIR/attestation/heartbeat.json` (`attestation.heartbeat/1`, attestation-schema).

attestation's `attest runs status` / `runs watch` judge an in-flight job from its state.json, which changes only on a
transition, and otherwise from file mtimes and a 2 h default. A beat replaces that guess with evidence: when the job
last made PROGRESS, which process made it (host, pid), and how far it is (`step`).

Where smeltery beats, and why only there: at its progress points, never on a timer.

- each SCF finishing (`calc_log.append_row`, which both a plain run's checkpoint and a `--temporal` run write
  through), `step` = SCFs this process has finished in the run;
- each stage completing (`reuse.RunStages`).

A timer (a supervisor polling its child, a Temporal activity's own heartbeat loop) keeps beating while the SCF child
is deadlocked, which is exactly what the beat is evidence against; the schema's writer refuses a background thread for
the same reason. So a long single SCF shows as an old beat, and attestation still reads it as "may be alive".

A run with no `attestation/state.json` is not a job (a plain `smeltery run`): nothing is written. The beat is removed
when the job settles (`jobs.settle`), whoever settles it: a settled job is not beating.

Requires attestation-schema >= 0.3 (the heartbeat module). With an older one, or without the `attestation` extra,
every function here does nothing: liveness must never cost a run.
"""

from __future__ import annotations

import contextlib
import os
import threading
from pathlib import Path

try:
    from attestation_schema.heartbeat import HeartbeatWriter, heartbeat_path
    from attestation_schema.state import read_state
except ImportError:  # no `attestation` extra, or attestation-schema < 0.3 (no heartbeat module)
    HeartbeatWriter = None  # type: ignore[assignment,misc]

AVAILABLE = HeartbeatWriter is not None

_LOCK = threading.Lock()
#: (resolved run dir, pid) -> (writer, steps beaten). Keyed by pid: a forked worker gets its own writer.
#: None = looked, not a job (state.json is written before a job's run starts, so a miss stays a miss).
_WRITERS: dict[tuple[str, int], list | None] = {}


def _writer(run_dir: Path) -> list | None:
    assert HeartbeatWriter is not None  # beat() returns before here without the module
    key = (str(run_dir), os.getpid())
    if key in _WRITERS:
        return _WRITERS[key]
    try:
        st = read_state(run_dir)
    except Exception:  # noqa: BLE001 - an unreadable state.json is attestation's to report, not a reason to fail a run
        return None  # not cached: the next beat looks again
    got = None if st is None else [HeartbeatWriter(run_dir, run_id=st.run_id), 0]
    _WRITERS[key] = got
    return got


def beat(run_dir: str | os.PathLike[str] | None, *, progressed: bool = True) -> None:
    """Record that the job in `run_dir` made progress (one SCF or one stage). Throttled by the writer (15 s); never
    raises. `progressed=False` beats without counting a step (a stage boundary)."""
    if not AVAILABLE or run_dir is None:
        return
    try:
        with _LOCK:
            w = _writer(Path(run_dir).resolve())
            if w is None:
                return
            if progressed:
                w[1] += 1
            w[0].beat(w[1])
    except Exception:  # noqa: BLE001 - liveness evidence must never cost a run
        return


def clear(run_dir: str | os.PathLike[str]) -> None:
    """Remove the job's beat and forget this process's writer: the job has settled. Unlike `HeartbeatWriter.stop`,
    this removes a beat another process wrote (a Temporal worker's, a dead runner's): settling is the end of the job
    whoever beat last, and a beat beside a terminal state would claim a settled job is alive."""
    if not AVAILABLE:
        return
    with contextlib.suppress(Exception):
        path = Path(run_dir).resolve()
        with _LOCK:
            for key in [k for k in _WRITERS if k[0] == str(path)]:
                del _WRITERS[key]
        heartbeat_path(path).unlink(missing_ok=True)
