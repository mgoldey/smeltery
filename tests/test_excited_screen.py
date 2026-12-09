"""The excited-state screen: `ExcitedScreen` (the loop's scorer for a dye / quencher objective) and `run_loop` with it.

ferric is needed; the whole file is skipped without it. The level is CIS/STO-3G (`cis-sto3g`) on tiny molecules and one
conformer: the plumbing (what is written, what the loop reads back, failure and cache handling), not accuracy.
"""

from __future__ import annotations

import json

import pytest

from smeltery import al
from smeltery.excited import ExcitedStateError, ExcitedStates
from smeltery.excited_screen import RECORDS_FILE, ExcitedScreen, ExcitedScreenError

ferric = pytest.importorskip("ferric")
pytestmark = pytest.mark.skipif(not hasattr(ferric, "run_tddft"), reason="ferric without run_tddft")

LIGANDS = {"reference": "C=O", "c000-0": "CC=O", "c000-1": "C=CC=O"}


def tier() -> ExcitedStates:
    return ExcitedStates(preset="cis-sto3g", n_roots=3, n_conformers=1, seed=7)


def counting(t: ExcitedStates, fail: set[str] = frozenset()) -> list[str]:
    """Wrap `t.run` to record which SMILES it computed, and to fail on `fail`."""
    seen: list[str] = []
    real = t.run

    def run(cands, ctx=None):
        for c in cands:
            seen.append(c.smiles)
            if c.smiles in fail:
                raise ExcitedStateError(f"{c.name}: forced failure")
        real(cands, ctx)

    t.run = run  # type: ignore[method-assign]
    return seen


def test_the_screen_writes_the_record_the_loop_reads(tmp_path):
    out = ExcitedScreen(tier()).run(LIGANDS, tmp_path / "it", campaign="al:t", arm="iter-000", ext={"x": 1})
    assert out.state == "complete" and out.failures == {}
    rec = json.loads(out.record_path.read_text())
    assert out.record_path.name.startswith("run-") and rec["schema"] == "smeltery.excited-screen/1"
    assert rec["arm"] == "iter-000" and rec["ext"] == {"x": 1} and rec["campaign"] == "al:t"
    assert rec["method_tier"]["id"].startswith("tda-hf/sto-3g")
    s1 = rec["results"]["S1_eV"]
    assert set(s1) == set(LIGANDS) and all(row["n"] == 1 and row["mean"] > 0 for row in s1.values())
    assert rec["results"]["units"]["S1_eV"] == "eV"
    jsonl = (tmp_path / "it" / RECORDS_FILE).read_text().splitlines()
    assert [json.loads(line)["name"] for line in jsonl] == list(LIGANDS)
    # what the loop does with it
    scored = al._scores_for(rec, ["c000-0", "c000-1"], 0, {"c000-0": "CC=O", "c000-1": "C=CC=O"}, "S1_eV")
    assert [c.score for c in scored] == [s1["c000-0"]["mean"], s1["c000-1"]["mean"]]


def test_a_molecule_the_tier_fails_on_is_recorded_not_fatal(tmp_path):
    t = tier()
    counting(t, fail={"C=CC=O"})
    out = ExcitedScreen(t).run(LIGANDS, tmp_path / "it")
    assert out.state == "complete" and list(out.failures) == ["c000-1"]
    rec = json.loads(out.record_path.read_text())
    assert rec["results"]["S1_eV"]["c000-1"] == {"mean": None, "sem": None, "n": 0}
    assert "forced failure" in rec["failures"]["c000-1"]
    assert rec["results"]["S1_eV"]["c000-0"]["n"] == 1


def test_a_batch_where_everything_fails_ends_failed(tmp_path):
    t = tier()
    counting(t, fail={"C=O", "CC=O", "C=CC=O"})
    out = ExcitedScreen(t).run(LIGANDS, tmp_path / "it")
    assert out.state == "failed" and out.record_path is None and "every molecule" in out.message
    assert not list((tmp_path / "it").glob("run-*.json"))


def test_a_molecule_is_computed_once_per_tier_across_iterations_and_processes(tmp_path):
    t1 = tier()
    seen1 = counting(t1)
    ExcitedScreen(t1, cache_dir=tmp_path / "cache").run(LIGANDS, tmp_path / "a")
    assert sorted(seen1) == sorted(["C=O", "CC=O", "C=CC=O"])
    # same loop, next iteration: the reference is not recomputed (in memory) ...
    t2 = tier()
    seen2 = counting(t2)
    screen = ExcitedScreen(t2, cache_dir=tmp_path / "cache")
    screen.run({"reference": "C=O", "c001-0": "OC=O", "c001-1": "CCC=O"}, tmp_path / "b")
    assert sorted(seen2) == sorted(["O=CO", "CCC=O"])  # ... nor across a restart (disk), canonical SMILES
    # a different level of theory is a different key: nothing is reused
    t3 = ExcitedStates(preset="cis-sto3g", n_roots=2, n_conformers=1, seed=7)
    seen3 = counting(t3)
    ExcitedScreen(t3, cache_dir=tmp_path / "cache").run({"reference": "C=O", "c002-0": "CC=O"}, tmp_path / "c")
    assert sorted(seen3) == ["C=O", "CC=O"]


def test_the_same_iteration_run_again_writes_the_same_record(tmp_path):
    a = ExcitedScreen(tier()).run(LIGANDS, tmp_path / "it")
    b = ExcitedScreen(tier()).run(LIGANDS, tmp_path / "it")
    assert a.record_path == b.record_path
    other = ExcitedScreen(tier())
    with pytest.raises(ExcitedScreenError, match="different run record"):
        other.run({"reference": "C=O", "z": "CCC=O"}, tmp_path / "it")


def test_a_bad_smiles_is_the_callers_error(tmp_path):
    with pytest.raises(ExcitedScreenError, match="unparseable"):
        ExcitedScreen(tier()).run({"reference": "C=O", "x": "not-a-smiles("}, tmp_path / "it")


def test_the_solvent_is_part_of_the_screens_identity():
    vac = ExcitedScreen(tier())
    sol = ExcitedScreen(ExcitedStates(preset="cis-sto3g", n_roots=3, n_conformers=1, seed=7, solvent="water"))
    assert vac.identity() != sol.identity()
    assert vac._key("C=O") != sol._key("C=O")  # noqa: SLF001 - the cache key is the contract under test
    assert sol.identity()["method_tier"]["solvent"]["solvent"] == "water"


# ---- the loop ---------------------------------------------------------------------------------------------------


def loop(tmp_path, pool, **kw):
    kw.setdefault("iterations", 2)
    kw.setdefault("quantity", "S1_eV")
    return al.run_loop(
        loop="t",
        target=None,
        reference_smiles="C=O",
        proposer=al.PoolProposer(pool, seed=0),
        batch=2,
        settings=None,
        out_dir=tmp_path / "loop",
        screener=ExcitedScreen(tier(), cache_dir=tmp_path / "loop" / "excited-cache", parent_smiles="C=O"),
        **kw,
    )


POOL = ["CC=O", "C=CC=O", "OC=O", "CCC=O"]


def test_the_loop_scores_through_the_excited_screen(tmp_path):
    m = loop(tmp_path, POOL)
    assert m.target == al.LIGAND_ONLY and m.stopped["reason"] == "iterations"
    assert [it.state for it in m.iterations] == ["complete", "complete"]
    cands = [c for it in m.iterations for c in it.candidates]
    assert len(cands) == 4 and all(c["score"] is not None and c["n"] == 1 for c in cands)
    assert all(it.core_record_sha256 is None for it in m.iterations)  # no attestation core record, said plainly
    rec = json.loads(next((tmp_path / "loop" / "iter-000").glob("run-*.json")).read_text())
    assert rec["ext"]["smeltery.al"]["screen"]["screen"] == "excited-states"
    assert rec["ext"]["smeltery.al"]["iteration"] == 0


def test_a_target_value_objective_scores_the_distance(tmp_path):
    m = loop(tmp_path, POOL, iterations=1, target_value=4.0)
    assert m.objective == {"quantity": "S1_eV", "direction": "target", "target": 4.0}
    for c in m.iterations[0].candidates:
        assert c["score"] == pytest.approx(abs(c["value"] - 4.0))


def test_the_loop_resumes_and_exhausts(tmp_path):
    loop(tmp_path, POOL, iterations=1)
    m = loop(tmp_path, POOL, iterations=3)
    assert [it.iteration for it in m.iterations] == [0, 1]
    assert m.stopped["reason"] == "exhausted"


def test_a_budget_cannot_be_shown_for_an_unpriced_screen(tmp_path):
    m = loop(tmp_path, POOL, budget_cpu_h=1.0)
    assert m.stopped["reason"] == "over_budget" and "not priced" in m.stopped["detail"]


def test_the_cli_refuses_the_combinations_that_make_no_sense(tmp_path, capsys):
    pool = tmp_path / "pool.smi"
    pool.write_text("\n".join(POOL))
    base = ["run", "--loop", "t", "--reference-smiles", "C=O", "--pool", str(pool), "--iterations", "1", "--batch", "2"]
    out = ["--out", str(tmp_path / "o")]
    assert al.al_main([*base, *out]) == 2  # neither a target nor --excited
    assert "--target is required" in capsys.readouterr().err
    assert al.al_main([*base, *out, "--excited", "cis-sto3g"]) == 2  # paired_ddE is not written
    assert "pass --quantity" in capsys.readouterr().err
    assert al.al_main([*base, *out, "--excited", "cis-sto3g", "--quantity", "S1_eV", "--budget", "1"]) == 2
    assert "unpriced" in capsys.readouterr().err
    assert al.al_main([*base, *out, "--excited", "nope", "--quantity", "S1_eV"]) == 2
    assert "unknown preset" in capsys.readouterr().err
