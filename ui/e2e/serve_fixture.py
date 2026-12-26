"""Serve Bench over three real fixture runs for the browser tests.

Builds, under a fresh temporary root, run directories with `tests/gui_fixture.make_run_dir`:
  a_resolved/out     -- RESOLVED
  b_unranked/out     -- UNRANKED (keep=2 falls inside a tie group)
  c_incomplete/out   -- INCOMPLETE (results.cut deleted, as when a task dies mid-SCF)
and copies the shipped azo-dyes run, a real excited-state run, to f_spectra/out (its calibration shift is -0.04 nm,
too small to see, so it is made SHIFT_NM here);
writes what a test needs to know about them to e2e/.fixture.json, and serves `smeltery bench` on BENCH_E2E_PORT.
BENCH_E2E_BROKEN_QUEUE=1 serves with a task queue that raises, for the degraded-panel tests.

Tests read expected values from .fixture.json and the API, never from constants in the test.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

from fastapi import Request
from pydantic import BaseModel

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(REPO / "tests"))
sys.path.insert(0, str(REPO / "src"))

import gui_fixture  # noqa: E402
from gui_fixture import make_run_dir  # noqa: E402

#: (name, make_run_dir kwargs, delete the cut?, floor). d_floor has a non-zero floor, so its forest plot draws the
#: +/- floor band that the others (floor 0) correctly do not.
RUNS = (
    ("a_resolved", {}, False, 0.0),
    ("b_unranked", {"unranked": True}, False, 0.0),
    ("c_incomplete", {}, True, 0.0),
    ("d_floor", {}, False, 1.0),
    ("e_noposes", {}, False, 0.0),
)
#: Result keys a record written before pose output lacks (docs/gui-contract.md section 1).
POSE_KEYS = ("per_pose", "units", "poses", "field", "receptor")
#: The calibration shift f_spectra is given.
SHIFT_NM = 25.0


def spectra_run(out: Path) -> Path:
    """The shipped azo-dyes run with its calibration shift made SHIFT_NM. Only what the shift moves is changed: the
    calibrated bands. The roots, and so the curve and the sticks, are the recorded ones."""
    shutil.copytree(REPO / "src" / "smeltery" / "prebuilt" / "azo-dyes" / "run", out)
    (path,) = out.glob("run-*.json")
    rec = json.loads(path.read_text())
    rec["results"]["calibration"]["shift_nm"] = SHIFT_NM
    for q in rec["results"]["per_pose"].values():
        q["lambda_calibrated_nm"] = [v + SHIFT_NM for v in q["lambda_max_nm"]]
    path.write_text(json.dumps(rec))
    return path


def build(root: Path) -> list[dict]:
    out = []
    for name, kw, incomplete, floor in RUNS:
        gui_fixture.FLOOR = floor
        d = make_run_dir(root / name, **kw)
        rec_path = next(d.glob("run-*.json"))
        rec = json.loads(rec_path.read_text())
        if incomplete:
            del rec["results"]["cut"]
            rec_path.write_text(json.dumps(rec))
        if name == "e_noposes":
            for k in POSE_KEYS:
                rec["results"].pop(k, None)
            rec_path.write_text(json.dumps(rec))
        out.append(
            {
                "name": name,
                "path": str(rec_path),
                "out_dir": str(d),
                "campaign": rec["campaign"],
                "digest": rec["input_digest"],
            }
        )
    gui_fixture.FLOOR = 0.0
    path = spectra_run(root / "f_spectra" / "out")
    rec = json.loads(path.read_text())
    out.append(
        {
            "name": "f_spectra",
            "path": str(path),
            "out_dir": str(path.parent),
            "campaign": rec["campaign"],
            "digest": rec["input_digest"],
        }
    )
    return sorted(out, key=lambda r: r["path"])


class BrokenQueue:
    """A task backend that is down: every call raises, so the panel must degrade and the rest must not."""

    def _down(self):
        raise RuntimeError("task backend unreachable (BENCH_E2E_BROKEN_QUEUE)")

    def list(self, status=None):
        self._down()

    def submit(self, *a, **kw):
        self._down()

    def get(self, tid):
        return None

    def cancel(self, tid):
        self._down()

    def tail_log(self, tid, lines=40):
        raise KeyError(tid)


class E2ETask(BaseModel):
    """What `POST /e2e/tasks` takes. Declared at module level: FastAPI resolves a handler's annotations against
    module globals, and this file uses `from __future__ import annotations`, so a local class is invisible to it."""

    name: str
    command: list[str]
    memory_limit_gb: float | None = None


def add_e2e_task_route(app: Any) -> None:
    """`POST /e2e/tasks`: put a chosen command on the queue, for the work-panel tests (a sleeper, a quiet task, a
    memory hog). Fixture-only: Bench itself has no route that runs an arbitrary command, by design."""

    @app.post("/e2e/tasks", status_code=201, include_in_schema=False)
    def submit(request: Request, body: E2ETask) -> dict:
        q = request.app.state.task_queue
        tid = q.submit(body.name, body.command, memory_limit_gb=body.memory_limit_gb)
        return {"id": tid}


def main() -> int:
    import uvicorn

    from smeltery.bench.app import build_app

    port = int(os.environ.get("BENCH_E2E_PORT", "8799"))
    root = Path(tempfile.mkdtemp(prefix="bench-e2e-"))
    runs = build(root)
    from smeltery.bench.adapters.run_store import run_id

    for i, r in enumerate(runs):
        r["idx"] = i  # the position in this listing, for the pages that offer the nth run
        r["id"] = run_id(root, Path(r["path"]), r["digest"])  # the stable id every /run/<id> URL uses
    pdb = HERE / "data" / "site.pdb"
    (HERE / ".fixture.json").write_text(
        json.dumps({"root": str(root), "runs": runs, "study": "bench.study_dag_fixture", "pdb": str(pdb)}, indent=1)
    )
    app = build_app(root, studies=("bench.study_dag_fixture", "bench.study_fixture"))
    # The production stall threshold is minutes, which no browser test can wait out, and the sampler's default
    # interval is a second. Both are shortened here so HPC-004/HPC-002 are reachable; nothing else depends on them.
    queue = app.state.task_queue
    if hasattr(queue, "stall_after_s"):
        queue.stall_after_s = 3.0
        queue.sample_interval_s = 0.1
    from fastapi.testclient import TestClient

    add_e2e_task_route(app)
    # The fixture run is built in code and records no config file, so forking it is refused unless the rebuild is
    # asked for -- which is the honest thing to ask here, because a rebuild is what this is. Writing a config.toml
    # beside the fixture run to make the fork an ordinary copy would mean inventing a config that never ran, which
    # is what the refusal exists to prevent.
    made = TestClient(app, base_url=f"http://127.0.0.1:{port}").post(  # e2e/bench.ts PIPELINE
        "/api/pipelines",
        json={"name": "e2e", "from_run": runs[0]["id"], "rebuild_from_record": True},
    )
    assert made.status_code == 201, made.text
    if os.environ.get("BENCH_E2E_BROKEN_QUEUE"):
        app.state.task_queue = BrokenQueue()
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
