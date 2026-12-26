"""A benchmark, a ladder or a path run has somewhere to be read.

`smeltery.workflows` writes runs that answer a question about a method rather than ranking candidates, and Bench
left them out of its listing because every column of the Runs table is empty for them. Leaving them out was right;
leaving them nowhere was not, since a run that computes for minutes and then cannot be read in the app is the gap
this whole screen exists to close.
"""

from __future__ import annotations

import json
from pathlib import Path


def _workflow_record(run_dir: Path, kind: str, results: dict) -> Path:
    """A finished workflow record beside `run_dir`, as `smeltery.workflows.run` writes one."""
    rec = {
        "campaign": f"{kind}-example",
        "input_digest": "abc123def456",
        "inputs": {},
        "tiers": {},
        "results": {"workflow": kind, **results},
    }
    p = Path(run_dir) / "run-abc123def456.json"
    p.write_text(json.dumps(rec), encoding="utf-8")
    return p


BENCHMARK = {
    "answer": "GFN2-xTB is 1.42 kcal/mol out on average over 8 alkanes.",
    "seconds": 174.5,
    "files": ["geometries.xyz"],
    "calculations": {"total": 16, "reused": 4, "failed": 0, "file": "calcs.jsonl"},
    # The section as `benchmark_set` writes it. Kept faithful on purpose: a fixture that is only nearly the real
    # shape would pass while the route failed on every real record, which is what the first version of this did.
    "benchmark": {
        "set": {
            "title": "GMTKN55 ALK8",
            "unit": "kcal/mol",
            "entries": 8,
            "entries_sharing_a_structure": 0,
            "source": "GMTKN55 (Goerigk et al.), CC BY 4.0",
        },
        "levels": [{"level": "gfn2", "mae": 1.42, "mean_error": -0.31, "rmsd": 1.77, "max_abs_error": 3.1}],
        "entries": [{"name": "ALK8-1", "reference": -12.4, "errors": {"gfn2": 1.2}}],
        "comparisons": [],
        "failures": [],
    },
}


def test_a_workflow_run_is_listed_with_the_sentence_it_answered(client_for, tmp_path):
    """The listing's whole job: a person who ran a benchmark can find it, and read what it concluded without
    opening it. The answer is the workflow's own sentence, not one this screen invents."""
    root = tmp_path / "wf"
    root.mkdir()
    _workflow_record(root, "benchmark", BENCHMARK)
    c, _ = client_for(root)

    rows = c.get("/api/workflow-runs").json()
    assert len(rows) == 1, rows
    assert rows[0]["workflow"] == "benchmark"
    assert rows[0]["answer"] == BENCHMARK["answer"]
    assert rows[0]["campaign"] == "benchmark-example"

    # And it stays out of the Runs listing, whose columns describe a screen and say nothing about this.
    assert c.get("/api/runs").json() == []


def test_reading_one_serves_the_workflows_own_table_and_the_section_behind_it(client_for, tmp_path):
    """The table comes from the workflow, not from Bench. Three workflows lay their results out three ways and the
    shapes have nothing in common, so teaching the app each one would be three layouts to keep in step with three
    modules. Serving `format_results` means the app and `smeltery run` cannot disagree about what a run answered.
    """
    root = tmp_path / "wf"
    root.mkdir()
    _workflow_record(root, "benchmark", BENCHMARK)
    c, _ = client_for(root)

    rid = c.get("/api/workflow-runs").json()[0]["id"]
    doc = c.get(f"/api/workflow-runs/{rid}").json()
    assert doc["answer"] == BENCHMARK["answer"]
    assert doc["table_error"] is None, doc["table_error"]
    assert "GMTKN55 ALK8" in doc["table"] and "ALK8-1" in doc["table"]
    assert doc["section"]["set"]["unit"] == "kcal/mol"  # the structured data, for a screen that draws it later
    assert doc["files"] == ["geometries.xyz"]
    assert doc["calculations"]["reused"] == 4


def test_a_workflow_this_build_cannot_lay_out_still_serves_its_answer(client_for, tmp_path):
    """A record from a newer Smeltery, or one whose section is older than its formatter. The answer and the
    section are the run's own words and data and are still worth reading, so the page says what it could not lay
    out rather than returning an error for the whole run."""
    root = tmp_path / "wf"
    root.mkdir()
    _workflow_record(root, "not-a-workflow-this-build-has", {"answer": "something was concluded."})
    c, _ = client_for(root)

    rid = c.get("/api/workflow-runs").json()[0]["id"]
    doc = c.get(f"/api/workflow-runs/{rid}").json()
    assert doc["answer"] == "something was concluded."
    assert doc["table"] is None
    assert "cannot lay out" in doc["table_error"] and "not-a-workflow-this-build-has" in doc["table_error"]


def test_an_unknown_workflow_run_is_404(client_for, tmp_path):
    root = tmp_path / "wf"
    root.mkdir()
    c, _ = client_for(root)
    assert c.get("/api/workflow-runs/nope").status_code == 404
