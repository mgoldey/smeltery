"""The core run record (`attestation.run/1`) an excited-screen iteration writes (`smeltery.excited_core`).

The record has to pass attestation's own conformance suite: attestation's ledger quarantines a run that breaks any
rule, so checking here fails smeltery's CI instead of a user's `attest runs scan`.
"""

from __future__ import annotations

import hashlib
import json
import math

import pytest

from smeltery import al, core_record, excited_core
from smeltery.excited import QUANTITIES, ExcitedStates
from smeltery.excited_screen import ExcitedScreen

pytestmark = pytest.mark.skipif(not core_record.AVAILABLE, reason="needs the attestation extra")
conformance = pytest.importorskip(
    "attestation_schema.conformance", reason="the conformance suite is in attestation-schema >= 0.2"
)

LIGANDS = {"parent": "C=O", "acetaldehyde": "CC=O", "formic": "OC=O"}


def screen_once(tmp_path, *, arm="iter-000", **kw):
    tier = ExcitedStates(preset="cis-sto3g", n_roots=3, n_conformers=1, seed=7)
    out = tmp_path / "iter"
    outcome = ExcitedScreen(tier, parent_smiles="C=O").run(
        LIGANDS, out, campaign="al:t", arm=arm, ext={"smeltery.al": {"loop": "t", "iteration": 0}}, **kw
    )
    return out, outcome


def run_json(out):
    return json.loads((out / "attestation" / "run.json").read_text())


def by_name(rec, name):
    return [m for m in rec["metrics"] if m["name"] == name]


def test_the_record_passes_attestations_conformance_suite(tmp_path):
    out, outcome = screen_once(tmp_path, arm_quantity="S1_eV", arm_direction="min")
    assert outcome.state == "complete" and outcome.core_record_path == out / "attestation" / "run.json"
    report = conformance.check_run_dir(out)  # outputs re-hashed too
    assert report.ok, report.violations


def test_the_record_states_the_run(tmp_path):
    out, outcome = screen_once(tmp_path)
    rec = run_json(out)
    legacy = json.loads(outcome.record_path.read_text())
    assert rec["run_id"] == outcome.record_path.stem.removeprefix("run-")
    assert rec["family"] == "al:t" and rec["arm"] == "iter-000" and rec["status"] == "complete"
    assert rec["seeds"] == {"conformers": 7}
    assert rec["config"]["screen"]["method_tier"]["id"] == "tda-hf/sto-3g"
    assert rec["ext"]["smeltery.al"] == {"loop": "t", "iteration": 0}  # the loop's namespace, beside smeltery's
    assert rec["ext"]["smeltery"]["settings"] == legacy["settings"]
    names = {d["name"]: d for d in rec["data"]}
    assert set(names) == {outcome.record_path.name, "excited.jsonl", "attestation/digests.json"}
    assert names[outcome.record_path.name]["sha256"] == hashlib.sha256(outcome.record_path.read_bytes()).hexdigest()
    assert all(names[n]["role"] == "output" for n in (outcome.record_path.name, "excited.jsonl"))
    deps = {d["name"]: d for d in rec["dependencies"]}
    assert {"ferric", "python", "rdkit", "numpy"} <= set(deps)
    assert deps["ferric"]["version"] and deps["ferric"]["provenance"] in ("verified", "inferred")
    assert rec["code"]["version"]


def test_the_metrics_are_per_molecule_and_per_quantity_with_their_labels(tmp_path):
    out, _ = screen_once(tmp_path)
    rec = run_json(out)
    legacy_results = json.loads(next(out.glob("run-*.json")).read_text())["results"]
    for q in ("S1_eV", "lambda_max_nm"):
        for mol in LIGANDS:
            got = {
                m["name"].split(".")[-1]: m
                for m in rec["metrics"]
                if m["name"].startswith(q + ".") and m["labels"] == {"molecule": mol}
            }
            # a null (one conformer has no standard error; a molecule with no bright band has no lambda_max) is not
            # a metric, so the record carries exactly the numbers the screen's own record does
            want = {k for k, v in legacy_results[q][mol].items() if isinstance(v, int | float)}
            assert set(got) == want and "n" in want, (q, mol)
            if "mean" in got:
                assert got["mean"]["value"] == pytest.approx(legacy_results[q][mol]["mean"])
                assert got["mean"]["unit"] == legacy_results["units"][q] and got["mean"]["direction"] is None
            assert got["n"]["unit"] is None and got["n"]["value"] == legacy_results[q][mol]["n"]
    assert any(m["name"] == "S1_eV.mean" for m in rec["metrics"])
    assert by_name(rec, "screen.labelled")[0]["value"] == 3 and by_name(rec, "screen.failed")[0]["value"] == 0


def test_a_failed_molecule_is_counted_and_has_only_n(tmp_path):
    tier = ExcitedStates(preset="cis-sto3g", n_roots=3, n_conformers=1, seed=7)
    out = tmp_path / "iter"
    screen = ExcitedScreen(tier)
    real = tier.run
    tier.run = lambda cands, ctx: (
        (_ for _ in ()).throw(RuntimeError("no convergence")) if cands[0].smiles == "O=CO" else real(cands, ctx)
    )
    screen.run(LIGANDS, out, campaign="al:t", arm=None)
    rec = run_json(out)
    assert by_name(rec, "screen.labelled")[0]["value"] == 2 and by_name(rec, "screen.failed")[0]["value"] == 1
    formic = [m for m in rec["metrics"] if m["labels"] == {"molecule": "formic"} and m["name"].startswith("S1_eV.")]
    assert [(m["name"], m["value"]) for m in formic] == [("S1_eV.n", 0)]
    assert "formic" in rec["ext"]["smeltery"]["failures"]
    assert conformance.check_run_dir(out).ok


@pytest.mark.parametrize("arm_direction, pick", [("min", min), ("max", max)])
def test_a_named_arm_gets_the_label_free_arm_metrics_the_objective_ranks_on(tmp_path, arm_direction, pick):
    out, _ = screen_once(tmp_path, arm_quantity="S1_eV", arm_direction=arm_direction)
    rec = run_json(out)
    means = [m["value"] for m in rec["metrics"] if m["name"] == "S1_eV.mean"]
    best, mean = by_name(rec, "best_S1_eV")[0], by_name(rec, "mean_S1_eV")[0]
    assert best["value"] == pytest.approx(pick(means)) and best["direction"] == arm_direction
    assert mean["value"] == pytest.approx(sum(means) / len(means)) and best["labels"] == {}


def test_no_arm_metric_is_invented_for_a_target_value_objective_or_an_unnamed_arm(tmp_path):
    out, _ = screen_once(tmp_path)  # a named arm, but no direction: the objective is a target value
    assert not by_name(run_json(out), "best_S1_eV")
    out2 = tmp_path / "unnamed"
    ExcitedScreen(ExcitedStates(preset="cis-sto3g", n_roots=3, n_conformers=1, seed=7)).run(
        LIGANDS, out2, campaign="al:t", arm=None, arm_quantity="S1_eV", arm_direction="min"
    )
    assert not by_name(run_json(out2), "best_S1_eV")


def test_a_finished_record_is_never_restamped_and_a_foreign_record_is_refused(tmp_path):
    out, outcome = screen_once(tmp_path)
    with pytest.raises(FileExistsError):
        excited_core.write_core(outcome.record_path, quantities=list(QUANTITIES))
    foreign = tmp_path / "run-abc123abc123.json"
    foreign.write_text(json.dumps({"schema": "something-else"}))
    with pytest.raises(ValueError, match="not an excited-screen record"):
        excited_core.write_core(foreign, quantities=list(QUANTITIES))


def test_without_the_extra_the_screen_still_writes_its_record_and_says_so(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(core_record, "AVAILABLE", False)
    out, outcome = screen_once(tmp_path)
    assert outcome.state == "complete" and outcome.record_path.is_file() and outcome.core_record_path is None
    assert not (out / "attestation").exists() and "attestation" in capsys.readouterr().err


def test_the_loop_manifest_holds_each_iterations_record_digest_and_arm_metrics(tmp_path):
    m = al.run_loop(
        loop="t",
        target=None,
        reference_smiles="C=O",
        proposer=al.PoolProposer(["CC=O", "C=CC=O", "OC=O", "CCC=O"], seed=0),
        batch=2,
        settings=None,
        out_dir=tmp_path / "loop",
        iterations=2,
        quantity="S1_eV",
        direction="max",
        screener=ExcitedScreen(
            ExcitedStates(preset="cis-sto3g", n_roots=3, n_conformers=1, seed=7), parent_smiles="C=O"
        ),
    )
    assert len(m.iterations) == 2
    for it in m.iterations:
        d = tmp_path / "loop" / it.run_dir
        assert it.core_record_sha256 == hashlib.sha256((d / "attestation" / "run.json").read_bytes()).hexdigest()
        rec = run_json(d)
        assert rec["arm"] == it.arm and rec["family"] == "al:t"
        best = by_name(rec, "best_S1_eV")[0]
        assert best["direction"] == "max" and math.isfinite(best["value"])
        assert rec["ext"]["smeltery.al"]["iteration"] == it.iteration
        assert conformance.check_run_dir(d).ok
