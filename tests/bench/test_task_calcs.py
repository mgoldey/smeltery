"""What a live run has finished so far, line by line, from its own checkpoint.

`GET /api/tasks` gives `done`, `total` and `reused`: three numbers over the whole run. Per-candidate and per-pose
progress was worked out in the browser from them, which is arithmetic over an average rather than a fact. A run
whose first candidate has six poses and whose second has two is not half done when half its SCFs are, so the panel
could say a candidate was finished while its last pose was still running.

`GET /api/tasks/{id}/calcs` serves the checkpoint's own lines, so that question is answered by the run rather than
guessed from its totals.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from bench.fakes import FakeTaskQueue
from smeltery.bench.ports.task_queue import Task
from smeltery.checkpoint import PARTIAL


def _queue_with(out: Path, status: str = "running", command: list[str] | None = None) -> FakeTaskQueue:
    q = FakeTaskQueue()
    q.tasks.append(
        Task(
            id="t1",
            name="run Danuglipron",
            command=command if command is not None else ["smeltery", "run", "c.toml", "--out", str(out)],
            cwd="",
            status=status,
        )
    )
    return q


def _write(out: Path, rows: list[dict | str]) -> None:
    out.mkdir(parents=True, exist_ok=True)
    text = "".join((r if isinstance(r, str) else json.dumps(r)) + "\n" for r in rows)
    (out / PARTIAL).write_text(text, encoding="utf-8")


def test_the_lines_say_which_candidate_and_pose_rather_than_a_fraction(client_for, tmp_path):
    out = tmp_path / "out"
    _write(
        out,
        [
            {"candidate": "an1", "pose": 0, "leg": "vacuum", "rung": 0, "seconds": 12.5, "converged": True},
            {"candidate": "an1", "pose": 0, "leg": "field", "rung": 0, "seconds": 13.0, "converged": True},
            {"candidate": "an1", "pose": 1, "leg": "vacuum", "rung": 0, "seconds": 11.0, "converged": False},
        ],
    )
    c, _ = client_for(queue=_queue_with(out))
    r = c.get("/api/tasks/t1/calcs")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["present"] is True and body["torn"] == 0
    assert [(x["candidate"], x["pose"], x["leg"]) for x in body["calcs"]] == [
        ("an1", 0, "vacuum"),
        ("an1", 0, "field"),
        ("an1", 1, "vacuum"),
    ]
    assert [x["converged"] for x in body["calcs"]] == [True, True, False]  # a leg that did not converge is progress
    assert body["calcs"][0]["seconds"] == 12.5
    assert all(x["served"] is False for x in body["calcs"])


def test_a_served_leg_says_so_from_its_own_line(client_for, tmp_path):
    """Only a leg served from the store carries `reused_from`, so this is the line's answer rather than a guess."""
    out = tmp_path / "out"
    _write(
        out,
        [
            {"candidate": "an1", "pose": 0, "leg": "vacuum", "rung": 0, "seconds": 12.5},
            {
                "candidate": "an1",
                "pose": 0,
                "leg": "field",
                "rung": 0,
                "digest": "d" * 64,
                "reused_from": {"digest": "e" * 64, "run_id": "abc123abc123"},
            },
        ],
    )
    c, _ = client_for(queue=_queue_with(out))
    body = c.get("/api/tasks/t1/calcs").json()
    assert [x["served"] for x in body["calcs"]] == [False, True]
    assert body["calcs"][1]["seconds"] is None  # nothing ran for it in this run, so it took no time here


def test_a_torn_line_is_counted_rather_than_shown_as_a_crash(client_for, tmp_path):
    """A write cut short by a kill leaves half a line. Skipping it silently would show fewer SCFs than ran."""
    out = tmp_path / "out"
    _write(
        out,
        [
            {"candidate": "an1", "pose": 0, "leg": "vacuum", "rung": 0, "seconds": 1.0},
            '{"candidate": "an1", "pose": 0, "le',
            {"candidate": "an1", "pose": 1, "leg": "vacuum", "rung": 0, "seconds": 2.0},
        ],
    )
    c, _ = client_for(queue=_queue_with(out))
    body = c.get("/api/tasks/t1/calcs").json()
    assert body["torn"] == 1 and len(body["calcs"]) == 2


def test_a_finished_run_says_its_lines_are_in_its_record(client_for, tmp_path):
    """It deletes its checkpoint at the end, so an empty list here would read as a run that did nothing."""
    out = tmp_path / "out"
    out.mkdir(parents=True)
    c, _ = client_for(queue=_queue_with(out, status="done"))
    body = c.get("/api/tasks/t1/calcs").json()
    assert body["present"] is False and body["calcs"] == []
    assert "in its record" in body["reason"]


def test_a_run_that_has_not_started_its_first_scf_says_that_instead(client_for, tmp_path):
    out = tmp_path / "out"
    out.mkdir(parents=True)
    c, _ = client_for(queue=_queue_with(out, status="running"))
    body = c.get("/api/tasks/t1/calcs").json()
    assert body["present"] is False and "not written its first" in body["reason"]


def test_a_task_that_is_not_a_run_has_no_checkpoint_to_read(client_for, tmp_path):
    c, _ = client_for(queue=_queue_with(tmp_path, command=["smeltery", "doctor"]))
    body = c.get("/api/tasks/t1/calcs").json()
    assert body["present"] is False and "not a run" in body["reason"]


def test_a_plan_preview_runs_no_scf_so_it_has_none_either(client_for, tmp_path):
    out = tmp_path / "out"
    _write(out, [{"candidate": "an1", "pose": 0, "leg": "vacuum", "rung": 0}])
    c, _ = client_for(queue=_queue_with(out, command=["smeltery", "run", "c.toml", "--plan", "--out", str(out)]))
    body = c.get("/api/tasks/t1/calcs").json()
    assert body["present"] is False and "not a run" in body["reason"]


def test_the_tail_is_bounded_and_oldest_first_within_it(client_for, tmp_path):
    """A long run's checkpoint is large; a panel wants the end of it, in the order the run wrote it."""
    out = tmp_path / "out"
    _write(out, [{"candidate": "an1", "pose": i, "leg": "vacuum", "rung": 0} for i in range(50)])
    c, _ = client_for(queue=_queue_with(out))
    body = c.get("/api/tasks/t1/calcs?lines=5").json()
    assert [x["pose"] for x in body["calcs"]] == [45, 46, 47, 48, 49]


def test_an_unknown_task_is_404(client_for, tmp_path):
    c, _ = client_for(queue=FakeTaskQueue())
    assert c.get("/api/tasks/nope/calcs").status_code == 404


@pytest.mark.parametrize("bad", ["0", "5001"])
def test_the_line_count_is_bounded(client_for, tmp_path, bad):
    out = tmp_path / "out"
    _write(out, [{"candidate": "an1", "pose": 0, "leg": "vacuum", "rung": 0}])
    c, _ = client_for(queue=_queue_with(out))
    assert c.get(f"/api/tasks/t1/calcs?lines={bad}").status_code == 422
