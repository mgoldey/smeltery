"""smeltery.liveness: a campaign job's attestation/heartbeat.json, beaten from the SCF and stage logs.

Needs attestation-schema >= 0.3.0 (the `attestation` extra), the first release with `attestation_schema.heartbeat`.
"""

import os

import pytest

pytest.importorskip("attestation_schema.heartbeat")

from attestation_schema.heartbeat import Heartbeat, dumps_heartbeat, heartbeat_path, read_heartbeat  # noqa: E402
from attestation_schema.jobs import JobState  # noqa: E402
from attestation_schema.state import init_state, transition  # noqa: E402

from smeltery import liveness  # noqa: E402
from smeltery.calc_log import append_row  # noqa: E402
from smeltery.reuse import RunStages  # noqa: E402

SCF = {"candidate": "c1", "pose": 0, "leg": "vacuum", "energy": -1.0}


@pytest.fixture(autouse=True)
def _fresh_writers():
    liveness._WRITERS.clear()
    liveness._STEPS.clear()
    yield
    liveness._WRITERS.clear()
    liveness._STEPS.clear()


def _job(tmp_path, state=JobState.RUNNING, run_id="run-abc"):
    out = tmp_path / "r1"
    out.mkdir()
    init_state(out, run_id=run_id, backend="local", job_id="j1")
    if state is not JobState.SUBMITTED:
        transition(out, state)
    return out


def test_a_plain_run_gains_no_heartbeat(tmp_path):
    out = tmp_path / "plain"
    out.mkdir()
    append_row(out, SCF)
    assert not liveness.beat(out, force=True)
    assert not heartbeat_path(out).exists()


def test_a_submitted_job_does_not_beat_before_it_runs(tmp_path):
    out = _job(tmp_path, JobState.SUBMITTED)
    assert not liveness.beat(out, force=True)
    assert read_heartbeat(out) is None


def test_an_scf_line_beats_a_running_job_with_its_run_id_and_step(tmp_path):
    out = _job(tmp_path)
    append_row(out, SCF)
    hb = read_heartbeat(out)
    assert hb is not None
    assert (hb.run_id, hb.step, hb.seq, hb.pid) == ("run-abc", 1, 1, os.getpid())
    assert hb.interval_s == liveness.INTERVAL_S


def test_beats_are_throttled_but_every_scf_is_counted(tmp_path):
    out = _job(tmp_path)
    append_row(out, SCF)
    append_row(out, {**SCF, "leg": "field"})  # within the interval: counted, not written
    assert read_heartbeat(out).step == 1
    assert liveness.beat(out, force=True)
    assert read_heartbeat(out).step == 2


def test_an_outcome_line_is_progress_but_not_an_scf(tmp_path):
    out = _job(tmp_path)
    append_row(out, {"outcome": "scored", "candidate": "c1"})
    assert read_heartbeat(out).step == 0


def test_a_completed_stage_beats(tmp_path):
    out = _job(tmp_path)
    RunStages(out)._done({"stage": "plan"})
    assert read_heartbeat(out) is not None


def test_stop_removes_this_process_beat_and_forgets_the_writer(tmp_path):
    out = _job(tmp_path)
    liveness.beat(out, force=True)
    liveness.stop(out)
    assert read_heartbeat(out) is None
    assert not liveness._WRITERS


def test_stop_leaves_another_process_beat(tmp_path):
    out = _job(tmp_path)
    liveness.beat(out, force=True)
    other = Heartbeat(
        run_id="run-abc", host="elsewhere", pid=1, at="2026-12-07T00:00:00.000000Z", seq=9, interval_s=15, step=None
    )
    heartbeat_path(out).write_bytes(dumps_heartbeat(other))
    liveness.stop(out)
    assert read_heartbeat(out) == other


def test_a_bad_state_file_or_unwritable_directory_never_raises(tmp_path):
    out = tmp_path / "bad"
    (out / "attestation").mkdir(parents=True)
    (out / "attestation" / "state.json").write_text("{not json")
    assert not liveness.beat(out, scf=True, force=True)
    liveness.stop(out)
    assert not liveness.beat(None)
