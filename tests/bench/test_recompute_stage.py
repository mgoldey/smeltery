"""Re-running one stage of a finished run so its cached number can be checked.

`--stage-cache` had no bypass until now, so a served stage could only be trusted or thrown away: the one lever was
deleting the store and paying for everything again. `--recompute STAGE` runs that stage, and its SCF legs with it,
while leaving the stored entry where it is. This route is how Bench asks for that.

The recheck lands in a new directory beside the run rather than in it. `POST /runs/resume` refuses a directory
holding a record for the same reason: the record is a finished conclusion someone may have cited, and here it is
also the thing being compared against, so a recheck that overwrote it would have verified nothing.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from bench.fakes import FakeTaskQueue

from .conftest import record_path

STAGE = "field_interaction"


@pytest.fixture
def finished(tmp_path):
    """A finished run directory with a stage store behind it, where a real Bench puts one."""
    from gui_fixture import make_run_dir

    root = tmp_path / "bench-root"
    (root / "out").mkdir(parents=True, exist_ok=True)
    out = Path(make_run_dir(root / "out"))
    (out / "config.toml").write_text('campaign = "Danuglipron"\n', encoding="utf-8")
    return out


def _with_reuse(out: Path, entry: dict | None = None, present: bool = True) -> Path:
    """The record as a run made WITH a stage store leaves it: `results.reuse` with one cacheable stage."""
    p = record_path(out)
    rec = json.loads(p.read_text(encoding="utf-8"))
    if present:
        rec.setdefault("results", {})["reuse"] = {
            "schema": 1,
            "enabled": True,
            "stages": [
                entry
                if entry is not None
                else {
                    "stage": STAGE,
                    "kind": "measure",
                    "cacheable": True,
                    "recomputed": False,
                    "why": None,
                    "reused": True,
                    "output_digest_timeless": "a" * 64,
                }
            ],
        }
    else:
        rec.get("results", {}).pop("reuse", None)
    p.write_text(json.dumps(rec), encoding="utf-8")
    return out


def _submitted(q: FakeTaskQueue) -> tuple[str, list[str], str, str]:
    return q.submitted[-1]


def test_a_recheck_runs_the_stage_in_a_new_directory_beside_the_run(client_for, finished):
    """The stage runs rather than being served, and the record it is checked against is not written over."""
    out = _with_reuse(finished)
    q = FakeTaskQueue()
    c, _ = client_for(run_dir=out, queue=q)
    r = c.post(f"/api/runs/0/stages/{STAGE}/recompute")
    assert r.status_code == 201, r.text

    dest = out.parent / f"{out.name}-recheck-{STAGE}"
    assert dest.is_dir() and (dest / "config.toml").is_file()
    assert record_path(out).is_file()  # the run under test still holds its record

    (name, command, _cwd, note) = _submitted(q)
    assert command[command.index("--out") + 1] == str(dest)  # a new directory, not the one being checked
    assert command[command.index("--recompute") + 1] == STAGE
    assert "--stage-cache" in command  # the rest of the run is still served from the store
    assert STAGE in name and "Danuglipron" in name
    assert f"recheck of {out.name}" in note and f"stage={STAGE}" in note

    body = r.json()
    assert body["stage"] == STAGE
    assert body["out"].endswith(dest.name)
    # the field to compare on, because output_digest moves with each SCF's `seconds`
    assert body["compare"] == "output_digest_timeless"


def test_a_run_with_no_record_has_nothing_to_check(client_for, finished):
    out = _with_reuse(finished)
    record_path(out).unlink()
    c, _ = client_for(run_dir=out, queue=FakeTaskQueue())
    r = c.post(f"/api/runs/0/stages/{STAGE}/recompute")
    assert r.status_code in (404, 409), r.text


def test_a_run_made_without_a_store_says_so_rather_than_running(client_for, finished):
    """Nothing of it is in the store, so a fresh number would have nothing to be compared against."""
    out = _with_reuse(finished, present=False)
    q = FakeTaskQueue()
    c, _ = client_for(run_dir=out, queue=q)
    r = c.post(f"/api/runs/0/stages/{STAGE}/recompute")
    assert r.status_code == 409, r.text
    assert "without a stage store" in r.json()["reason"]
    assert q.submitted == [] and not (out.parent / f"{out.name}-recheck-{STAGE}").exists()


def test_a_stage_the_record_does_not_mention_is_refused_and_the_known_ones_named(client_for, finished):
    out = _with_reuse(finished)
    q = FakeTaskQueue()
    c, _ = client_for(run_dir=out, queue=q)
    r = c.post("/api/runs/0/stages/pocket_relax/recompute")
    assert r.status_code == 409, r.text
    assert "records no stage 'pocket_relax'" in r.json()["reason"]
    assert STAGE in r.json()["reason"]  # what it does record, so the caller can pick one
    assert q.submitted == []


def test_a_stage_that_is_not_cacheable_is_refused_with_the_records_own_reason(client_for, finished):
    """It was recomputed every run already, so a recheck would compare one fresh number against another."""
    out = _with_reuse(
        finished,
        entry={
            "stage": "cut",
            "kind": "rank",
            "cacheable": False,
            "recomputed": False,
            "why": "recomputed every run: arithmetic on the measurement, cheaper than a lookup",
            "reused": False,
        },
    )
    q = FakeTaskQueue()
    c, _ = client_for(run_dir=out, queue=q)
    r = c.post("/api/runs/0/stages/cut/recompute")
    assert r.status_code == 409, r.text
    reason = r.json()["reason"]
    assert "not cacheable" in reason and "cheaper than a lookup" in reason
    assert q.submitted == []


def test_a_recheck_that_has_already_been_started_is_not_started_again(client_for, finished):
    """Its directory holds the first recheck's own record; a second run into it would destroy that one."""
    out = _with_reuse(finished)
    q = FakeTaskQueue()
    c, _ = client_for(run_dir=out, queue=q)
    assert c.post(f"/api/runs/0/stages/{STAGE}/recompute").status_code == 201
    again = c.post(f"/api/runs/0/stages/{STAGE}/recompute")
    assert again.status_code == 409, again.text
    assert "already exists" in again.json()["reason"]
    assert len(q.submitted) == 1
