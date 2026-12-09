"""Every core record smeltery writes passes attestation's own conformance suite (`attestation_schema.conformance`).

attestation's ledger runs that suite on every scan and QUARANTINES a run that breaks any rule: it never enters the
ledger, and `attest runs scan` exits 1. Checking here fails smeltery's CI instead of a user's scan. The suite is in
attestation-schema >= 0.2 (the `attestation` extra resolves 0.3); without the extra the module skips. attestation's
cross-repo workflow also runs it against attestation's current schema (attestation's
docs/superpowers/specs/2026-12-03-cross-repo-flow-design.md).
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

conformance = pytest.importorskip(
    "attestation_schema.conformance", reason="the conformance suite is in attestation-schema >= 0.2"
)

import attestation_schema as schema  # noqa: E402

from smeltery import core_record, jobs  # noqa: E402

PREBUILT = Path(__file__).resolve().parent.parent / "src" / "smeltery" / "prebuilt"


@pytest.mark.parametrize("name", sorted(p.name for p in PREBUILT.iterdir() if (p / "run").is_dir()))
def test_every_converted_prebuilt_run_conforms(tmp_path, name):
    run_dir = tmp_path / name
    shutil.copytree(PREBUILT / name / "run", run_dir, ignore=shutil.ignore_patterns("temporal"))
    (legacy,) = run_dir.glob("run-*.json")
    core_record.write_core(legacy)
    report = conformance.check_run_dir(run_dir)  # outputs re-hashed too: what a producer's CI should run
    assert report.ok, report.violations


def test_a_jobs_failed_record_conforms(tmp_path):
    """The minimal record `jobs.settle` writes for a job that died (attestation reads these as failed runs)."""
    run = tmp_path / "run"
    jobs.init_state(run, run_id="r", backend="local", job_id="j")
    jobs.transition(run, schema.JobState.RUNNING)
    spec = schema.JobSpec("r", "tiny", None, {"campaign": "tiny"}, str(run))
    jobs.settle(run, spec, schema.JobState.FAILED, "boom", observer=True)
    report = conformance.check_run_dir(run)
    assert report.ok, report.violations
    assert json.loads((run / "attestation" / "run.json").read_text())["status"] == "failed"
