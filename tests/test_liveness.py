"""A campaign job's heartbeat (`smeltery.liveness`): written at progress points, removed when the job settles.

What attestation's `attest runs status` / `runs watch` read as liveness evidence. The heartbeat module is in
attestation-schema >= 0.3; with an older one every call is a no-op, which the first test pins whichever is installed.
"""

from __future__ import annotations

import json
import os

import pytest

pytest.importorskip("attestation_schema", reason="campaign jobs need attestation-schema (the `attestation` extra)")

import attestation_schema as schema  # noqa: E402

from smeltery import calc_log, jobs, liveness  # noqa: E402
from smeltery.reuse import RunStages  # noqa: E402

needs_heartbeat = pytest.mark.skipif(
    not liveness.AVAILABLE, reason="attestation-schema < 0.3 has no heartbeat module (liveness is a no-op)"
)


@pytest.fixture(autouse=True)
def _fresh_writers():
    liveness._WRITERS.clear()
    yield
    liveness._WRITERS.clear()


def _job(tmp_path, run_id="r"):
    run = tmp_path / "run"
    jobs.init_state(run, run_id=run_id, backend="local", job_id="j")
    jobs.transition(run, schema.JobState.RUNNING)
    return run


def _beat(run):
    return json.loads((run / "attestation" / "heartbeat.json").read_text())


def test_without_the_heartbeat_module_nothing_is_written_and_nothing_raises(tmp_path, monkeypatch):
    run = _job(tmp_path)
    monkeypatch.setattr(liveness, "AVAILABLE", False)
    calc_log.append_row(run, {"x": 1})
    liveness.clear(run)
    assert not (run / "attestation" / "heartbeat.json").exists()
    assert (run / "calcs.jsonl").read_text() == '{"x": 1}\n'


@needs_heartbeat
def test_an_scf_finishing_in_a_job_beats_with_its_run_id_pid_and_step(tmp_path):
    run = _job(tmp_path, run_id="job-7")
    calc_log.append_row(run, {"x": 1})
    hb = _beat(run)
    assert hb["schema"] == "attestation.heartbeat/1"
    assert (hb["run_id"], hb["pid"], hb["step"], hb["seq"]) == ("job-7", os.getpid(), 1, 1)
    from attestation_schema.heartbeat import loads_heartbeat  # >= 0.3 only, as is the marker above

    assert loads_heartbeat((run / "attestation" / "heartbeat.json").read_bytes()).run_id == "job-7"


@needs_heartbeat
def test_beats_are_throttled_but_steps_still_count(tmp_path):
    run = _job(tmp_path)
    for i in range(3):
        calc_log.append_row(run, {"x": i})
    assert _beat(run)["seq"] == 1  # the writer's 15 s throttle: one write
    w = liveness._WRITERS[(str(run.resolve()), os.getpid())]
    assert w is not None and w[1] == 3
    w[0].beat(w[1], force=True)
    assert (_beat(run)["seq"], _beat(run)["step"]) == (2, 3)


@needs_heartbeat
def test_a_completed_stage_beats_without_counting_a_step(tmp_path):
    run = _job(tmp_path)
    RunStages(run)._done({"stage": "plan"})
    assert _beat(run)["step"] == 0


@needs_heartbeat
def test_a_plain_run_that_is_not_a_job_never_beats(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    calc_log.append_row(out, {"x": 1})
    RunStages(out)._done({"stage": "plan"})
    assert not (out / "attestation").exists()


@needs_heartbeat
def test_settling_removes_the_beat_even_one_another_process_wrote(tmp_path):
    run = _job(tmp_path)
    calc_log.append_row(run, {"x": 1})
    path = run / "attestation" / "heartbeat.json"
    foreign = {**_beat(run), "pid": 1, "host": "a-temporal-worker"}
    from attestation_schema.heartbeat import dumps_heartbeat, heartbeat_from_dict

    path.write_bytes(dumps_heartbeat(heartbeat_from_dict(foreign)))
    spec = schema.JobSpec("r", "tiny", None, {"campaign": "tiny"}, str(run))
    st = jobs.settle(run, spec, schema.JobState.FAILED, "boom", observer=False)
    assert st.state is schema.JobState.FAILED
    assert not path.exists()
    assert (str(run.resolve()), os.getpid()) not in liveness._WRITERS


@needs_heartbeat
def test_a_beat_that_cannot_be_written_never_costs_the_run(tmp_path):
    run = _job(tmp_path)
    (run / "attestation" / "heartbeat.json").mkdir()  # the atomic rename onto a directory fails
    calc_log.append_row(run, {"x": 1})
    assert (run / "calcs.jsonl").read_text() == '{"x": 1}\n'


@needs_heartbeat
def test_an_unreadable_state_file_is_not_a_reason_to_fail_and_is_looked_at_again(tmp_path):
    run = _job(tmp_path)
    good = (run / "attestation" / "state.json").read_bytes()
    (run / "attestation" / "state.json").write_text("{not json")
    calc_log.append_row(run, {"x": 1})
    assert not (run / "attestation" / "heartbeat.json").exists()
    (run / "attestation" / "state.json").write_bytes(good)
    calc_log.append_row(run, {"x": 2})
    assert _beat(run)["run_id"] == "r"
