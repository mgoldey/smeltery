"""The excited-state tier (ferric's run_tddft / run_bse_tda) and the per-molecule result record.

ferric is needed; the whole file is skipped without it. The smoke level is CIS/STO-3G (`cis-sto3g`), the cheapest
preset, on tiny molecules -- the plumbing, not accuracy. Record shape and reductions are tested without ferric.
"""

from __future__ import annotations

import json
import math

import numpy as np
import pytest

from smeltery import excited_record as er
from smeltery.excited import ABSORPTION_MAX_RULE, GEOMETRY, QUANTITIES, ExcitedStates, Spectrum, absorption_max
from smeltery.model import Candidate

ferric = pytest.importorskip("ferric")
pytestmark = pytest.mark.skipif(not hasattr(ferric, "run_tddft"), reason="ferric without run_tddft")


# ---- the spectrum reduction (no ferric) ------------------------------------------------------------------------


def test_absorption_max_takes_the_brightest_root_in_the_window():
    # 4 eV dark, 3 eV bright (413 nm), 2.5 eV brighter (496 nm): the 2.5 eV root wins on brightness
    spec = Spectrum(energies_eV=(4.0, 3.0, 2.5), oscillator_strengths=(0.0, 0.2, 0.9))
    lam, e, f = absorption_max(spec, window_nm=(250.0, 1000.0), f_bright=0.01)
    assert e == pytest.approx(2.5)
    assert f == pytest.approx(0.9)
    assert lam == pytest.approx(1239.841984 / 2.5, rel=1e-6)


def test_absorption_max_is_nan_when_no_root_is_bright_enough_in_window():
    # a formaldehyde-like case: the only low root is dark, the bright roots are far in the UV (out of window)
    spec = Spectrum(energies_eV=(4.0, 10.0), oscillator_strengths=(1e-4, 0.5))
    lam, e, f = absorption_max(spec, window_nm=(250.0, 1000.0), f_bright=0.01)
    assert math.isnan(lam) and math.isnan(e) and math.isnan(f)


def test_absorption_max_respects_the_window_bounds():
    spec = Spectrum(energies_eV=(2.0,), oscillator_strengths=(1.0,))  # 620 nm
    assert math.isnan(absorption_max(spec, window_nm=(250.0, 500.0))[0])  # 620 nm is outside
    assert not math.isnan(absorption_max(spec, window_nm=(250.0, 1000.0))[0])


# ---- the tier configuration (no ferric call) -------------------------------------------------------------------


def test_preset_fills_the_method_tier_and_explicit_fields_override():
    t = ExcitedStates(preset="tda-b3lyp-svp")
    mt = t.method_tier()
    assert mt["method"] == "tda" and mt["functional"] == "b3lyp" and mt["basis"] == "def2-svp"
    assert "tda" in mt["id"] and "b3lyp" in mt["id"]
    t2 = ExcitedStates(preset="tda-b3lyp-svp", basis="sto-3g")
    assert t2.basis == "sto-3g"


def test_a_bse_functional_is_its_kohn_sham_starting_point():
    t = ExcitedStates(method="bse-tda", functional="pbe0", basis="sto-3g")
    assert t.method_tier()["id"] == "bse-tda-g0w0@pbe0/sto-3g"
    assert ExcitedStates(method="bse-tda", basis="sto-3g").method_tier()["id"] == "bse-tda-g0w0@hf/sto-3g"


def test_unknown_preset_and_method_are_refused():
    with pytest.raises(ValueError, match="unknown preset"):
        ExcitedStates(preset="nope")
    with pytest.raises(ValueError, match="method must be"):
        ExcitedStates(method="exciton")


def test_systematic_floor_is_unmeasured_and_unknown_quantity_raises():
    t = ExcitedStates(preset="cis-sto3g")
    assert t.systematic_floor("lambda_max_nm") is None
    with pytest.raises(KeyError):
        t.systematic_floor("not_a_quantity")


# ---- the tier running ferric -----------------------------------------------------------------------------------


def test_tier_runs_and_writes_every_declared_quantity():
    t = ExcitedStates(preset="cis-sto3g", n_roots=5, n_conformers=2, seed=7)
    cand = Candidate(name="formaldehyde", smiles="C=O")
    ctx: dict = {}
    t.run([cand], ctx)
    n_conf = len(t.spectra["formaldehyde"])
    assert n_conf >= 1  # rigid molecules prune to fewer than requested
    for q in QUANTITIES:
        assert q in cand.per_pose
        assert len(cand.per_pose[q]) == n_conf  # one sample per conformer
    assert ctx["excited_states"]["formaldehyde"] is t.spectra["formaldehyde"]
    # S1 is the lowest root and must be finite and positive
    assert all(e > 0 for e in cand.per_pose["S1_eV"])


def test_tier_computes_on_supplied_poses_when_present():
    """A pose tier upstream decides the geometry; the excited tier must use those poses, not re-embed."""
    from smeltery.excited import conformers

    poses = conformers("C=O", 1, seed=3)
    cand = Candidate(name="x", smiles="C=O", poses=list(poses))
    t = ExcitedStates(preset="cis-sto3g", n_roots=3)
    t.run([cand], {})
    assert len(cand.per_pose["S1_eV"]) == 1  # the one supplied pose, not n_conformers


def test_bse_tda_smoke():
    t = ExcitedStates(preset="bse-tda-svp", n_roots=3, n_conformers=1, seed=1)
    cand = Candidate(name="water", smiles="O")
    t.run([cand], {})
    assert len(t.spectra["water"][0].energies_eV) <= 3
    assert all(e > 0 for e in t.spectra["water"][0].energies_eV)


def _ferric_takes(fn_name, keyword=None):
    import inspect

    fn = getattr(ferric, fn_name, None)
    if fn is None:
        return False
    if keyword is None:
        return True
    try:
        return keyword in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return keyword in (getattr(fn, "__text_signature__", "") or "")


@pytest.mark.skipif(not _ferric_takes("run_tddft", "kernel"), reason="ferric without run_tddft(kernel=)")
def test_drpa_runs_and_differs_from_tdhf():
    def s1(method):
        t = ExcitedStates(method=method, basis="sto-3g", n_roots=3, n_conformers=1, seed=7)
        c = Candidate(name="x", smiles="C=O")
        t.run([c], {})
        return c.per_pose["S1_eV"][0]

    drpa, tdhf = s1("drpa"), s1("casida")
    assert drpa > 0 and math.isfinite(drpa)
    assert drpa != tdhf  # no exact exchange is a different response


@pytest.mark.skipif(not _ferric_takes("run_bse_full"), reason="ferric without run_bse_full")
def test_bse_full_runs_and_sits_below_bse_tda():
    def s1(method):
        t = ExcitedStates(method=method, basis="def2-svp", auxbasis="def2-svp-ri", n_roots=3, n_conformers=1, seed=1)
        c = Candidate(name="water", smiles="O")
        t.run([c], {})
        return c.per_pose["S1_eV"][0]

    full, tda = s1("bse"), s1("bse-tda")
    assert full > 0 and full <= tda + 1e-9  # the B block lowers the lowest root


# ---- the per-molecule record -----------------------------------------------------------------------------------


def _run_record(smiles="C=O", name="formaldehyde", parent="C=O"):
    t = ExcitedStates(preset="cis-sto3g", n_roots=5, n_conformers=2, seed=7)
    cand = Candidate(name=name, smiles=smiles)
    t.run([cand], {})
    return er.from_candidate(cand, t, parent_smiles=parent), t


def test_record_has_the_fixed_key_set_and_is_strict_json():
    rec, _ = _run_record()
    for key in (
        "schema",
        "id",
        "name",
        "smiles",
        "parent_smiles",
        "net_charge",
        "method_tier",
        "geometry",
        "excitations",
        "labels",
        "prediction",
        "measured",
        "units",
        "provenance",
    ):
        assert key in rec
    assert rec["schema"] == er.SCHEMA
    assert rec["prediction"] is None
    assert set(rec["labels"]) == set(QUANTITIES)
    # strict JSON: no NaN leaks (undefined labels are null-valued mean/sem, never "NaN")
    json.dumps(rec, allow_nan=False)
    assert rec["provenance"]["absorption_max_rule"] == ABSORPTION_MAX_RULE


def test_record_excitation_arrays_are_aligned_per_conformer():
    rec, _ = _run_record()
    e = rec["excitations"]["energies_eV"]
    f = rec["excitations"]["oscillator_strengths"]
    assert len(e) == len(f) >= 1  # one row per conformer
    assert len(e) == rec["geometry"]["n_conformers"]
    assert all(len(ei) == len(fi) for ei, fi in zip(e, f, strict=True))


def test_prediction_slot_is_write_once():
    rec, _ = _run_record()
    rec = er.with_prediction(rec, "lambda_max_nm", 300.0, 10.0, {"kind": "gp"}, iteration=1)
    assert rec["prediction"]["mean"] == 300.0 and rec["prediction"]["iteration"] == 1
    with pytest.raises(ValueError, match="already holds a prediction"):
        er.with_prediction(rec, "lambda_max_nm", 1.0, 1.0, None)


def test_measurement_slot_and_validate():
    rec, _ = _run_record()
    # force a computed label so validate has something to compare, independent of ferric's numbers
    rec["labels"]["lambda_max_nm"] = {"mean": 310.0, "sem": 5.0, "n": 2}
    rec = er.with_prediction(rec, "lambda_max_nm", 305.0, 8.0, "gp")
    rec = er.with_measurement(rec, 300.0, quantity="lambda_max_nm", sem=2.0, n=3, solvent="MeCN", source="lab")
    assert rec["measured"]["value"] == 300.0 and rec["measured"]["solvent"] == "MeCN"
    v = er.validate([rec], "lambda_max_nm")
    tier_id = rec["method_tier"]["id"]
    assert v[tier_id]["computed"]["mean_signed_error"] == pytest.approx(10.0)  # 310 - 300
    assert v[tier_id]["predicted"]["mean_signed_error"] == pytest.approx(5.0)  # 305 - 300


def test_measurement_rejects_a_nonfinite_value_and_unknown_quantity():
    rec, _ = _run_record()
    with pytest.raises(ValueError, match="finite number"):
        er.with_measurement(rec, float("nan"))
    with pytest.raises(ValueError, match="must name one of"):
        er.with_measurement(rec, 1.0, quantity="nope")


def test_jsonl_roundtrip_and_results_block_and_to_scored():
    rec, _ = _run_record()
    rec["labels"]["lambda_max_nm"] = {"mean": 420.0, "sem": 3.0, "n": 2}
    rec2, _ = _run_record(smiles="CC=O", name="acetaldehyde")
    rec2["labels"]["lambda_max_nm"] = {"mean": 410.0, "sem": None, "n": 1}
    import tempfile
    from pathlib import Path

    path = Path(tempfile.mkdtemp()) / "recs.jsonl"
    er.write_jsonl(path, [rec, rec2])
    back = er.read_jsonl(path)
    assert back == [rec, rec2]
    block = er.results_block(back, "lambda_max_nm")
    assert block["lambda_max_nm"]["formaldehyde"] == {"mean": 420.0, "sem": 3.0, "n": 2}
    assert block["units"]["lambda_max_nm"] == "nm"
    scored = er.to_scored(back, "lambda_max_nm")
    assert [round(s.score, 1) for s in scored] == [420.0, 410.0]
    assert scored[1].uncertainty is None  # single-conformer label has no SEM


def test_results_block_feeds_arm_metrics_for_a_nonpaired_quantity():
    """The excited record's results_block is exactly the shape core_record.arm_metrics reads once --quantity is
    threaded -- the plumbing the loop needs for a dye campaign that ranks on lambda_max_nm, not paired_ddE."""
    from smeltery.core_record import arm_metrics

    rec, _ = _run_record()
    rec["labels"]["lambda_max_nm"] = {"mean": 420.0, "sem": 3.0, "n": 2}
    rec2, _ = _run_record(smiles="CC=O", name="acetaldehyde")
    rec2["labels"]["lambda_max_nm"] = {"mean": 500.0, "sem": 4.0, "n": 2}
    results = er.results_block([rec, rec2], "lambda_max_nm")
    metrics = arm_metrics(results, quantity="lambda_max_nm", direction="max")  # red-shift is "better" here
    names = {m["name"]: m for m in metrics}
    assert names["best_lambda_max_nm"]["value"] == pytest.approx(500.0)
    assert names["best_lambda_max_nm"]["direction"] == "max"
    assert names["best_lambda_max_nm"]["unit"] == "nm"


def test_an_unspecified_azo_is_always_embedded_trans_and_a_stated_z_is_kept():
    """ETKDG alone embedded a CIS azo (CNNC 0 deg) for 2 of 12 seeds on an unspecified SMILES, silently giving a cis
    dye's wrong absorption. An unspecified N=N is defaulted to E; an explicit Z is respected."""
    from rdkit import Chem
    from rdkit.Chem import rdMolTransforms as T

    from smeltery.excited import conformers

    patt = Chem.MolFromSmarts("[c]N=N[c]")

    def dihedral(smiles: str, seed: int) -> float:
        pose = conformers(smiles, 1, seed)[0]
        m = Chem.AddHs(Chem.MolFromSmiles(smiles))
        conf = Chem.Conformer(m.GetNumAtoms())
        for i, xyz in enumerate(pose.coords_ang):
            conf.SetAtomPosition(i, tuple(float(v) for v in xyz))
        m.AddConformer(conf)
        return abs(T.GetDihedralDeg(m.GetConformer(), *m.GetSubstructMatch(patt)))

    for seed in range(12):
        assert dihedral("CN(C)c1ccc(N=Nc2ccc([N+](=O)[O-])cc2)cc1", seed) > 150
    assert dihedral("c1ccccc1/N=N\\c1ccccc1", 0) < 30


# ---- implicit solvent ------------------------------------------------------------------------------------------


def test_solvent_is_part_of_the_tier_identity():
    vac = ExcitedStates(preset="cis-sto3g")
    sol = ExcitedStates(preset="cis-sto3g", solvent="water")
    assert vac.method_tier()["solvent"] is None and vac.settings()["solvent"] is None
    assert sol.method_tier()["solvent"]["solvent"] == "water"
    assert vac.method_tier()["id"] != sol.method_tier()["id"]
    assert "water" in sol.method_tier()["id"]
    eq = ExcitedStates(preset="cis-sto3g", solvent="water", solvent_response="equilibrium")
    assert eq.method_tier()["id"] != sol.method_tier()["id"]


def test_solvent_misuse_is_refused():
    with pytest.raises(ValueError, match="need solvent"):
        ExcitedStates(preset="cis-sto3g", solvent_response="equilibrium")
    with pytest.raises(ValueError, match="need solvent"):
        ExcitedStates(preset="cis-sto3g", solvent_optical_epsilon=1.8)
    with pytest.raises(ValueError, match="solvent_response must be"):
        ExcitedStates(preset="cis-sto3g", solvent="water", solvent_response="bogus")
    with pytest.raises(ValueError, match="drpa has no implicit-solvent"):
        ExcitedStates(method="drpa", solvent="water")


@pytest.mark.skipif(
    "pcm_solvation" not in (getattr(getattr(ferric, "run_tddft", None), "__text_signature__", "") or ""),
    reason="ferric without run_tddft(solvent=, pcm_solvation=)",
)
def test_solvated_tier_runs_and_moves_the_roots():
    def s1(**kw):
        t = ExcitedStates(preset="cis-sto3g", n_roots=3, n_conformers=1, seed=7, **kw)
        c = Candidate(name="x", smiles="C=O")
        t.run([c], {})
        return c.per_pose["S1_eV"][0]

    vac, noneq, eq = s1(), s1(solvent="water"), s1(solvent="water", solvent_response="equilibrium")
    assert vac != noneq  # the solvated run moves S1
    assert noneq != eq  # the response dielectric is part of the answer


# ---- geometry optimization -------------------------------------------------------------------------------------


def test_geometry_optimization_is_part_of_the_tier_identity_and_absent_by_default():
    plain = ExcitedStates(preset="cis-sto3g")
    opt = ExcitedStates(preset="cis-sto3g", geometry_optimization="pbe-svp")
    assert "geometry_optimization" not in plain.settings()
    assert "geometry_optimization" not in plain.method_tier()  # every earlier record is unchanged
    assert opt.settings()["geometry_optimization"] == "pbe-svp"
    assert opt.method_tier()["geometry_optimization"] == "pbe-svp"
    assert opt.method_tier()["id"] != plain.method_tier()["id"]
    assert "+opt[pbe-svp]" in opt.method_tier()["id"]
    assert plain.geometry_recipe() == GEOMETRY
    assert "PBE/def2-SVP" in opt.geometry_recipe() and opt.geometry_recipe().startswith(GEOMETRY)
    assert "geometry optimization" in opt.estimate_cost([])["basis"]


def test_unknown_geometry_optimization_is_refused():
    with pytest.raises(ValueError, match="geometry_optimization must be"):
        ExcitedStates(preset="cis-sto3g", geometry_optimization="b3lyp-tzvp")


@pytest.mark.skipif(not hasattr(ferric, "run_optimize"), reason="ferric without run_optimize")
def test_geometry_optimization_relaxes_each_pose_and_leaves_the_input_poses_alone():
    c = Candidate(name="x", smiles="C=O")
    t = ExcitedStates(preset="cis-sto3g", n_roots=3, n_conformers=1, seed=7, geometry_optimization="pbe-svp")
    t.run([c], {})
    before, after = c.poses[0], t.optimized_poses["x"][0]
    assert before.symbols == after.symbols
    # the optimizer moved the atoms; the candidate's own poses are untouched
    assert float(np.abs(before.coords_ang - after.coords_ang).max()) > 1e-3
    assert t.spectra["x"][0].energies_eV
    # C=O bond length at PBE/def2-SVP, in Angstrom
    d = float(np.linalg.norm(after.coords_ang[0] - after.coords_ang[1]))
    assert 1.18 < d < 1.26
    plain = ExcitedStates(preset="cis-sto3g", n_roots=3, n_conformers=1, seed=7)
    c2 = Candidate(name="x", smiles="C=O")
    plain.run([c2], {})
    assert plain.optimized_poses == {}
    assert plain.spectra["x"][0].energies_eV != t.spectra["x"][0].energies_eV


@pytest.mark.skipif(not hasattr(ferric, "run_optimize"), reason="ferric without run_optimize")
def test_an_unconverged_optimization_is_refused_not_used(monkeypatch):
    import smeltery.excited as ex

    monkeypatch.setattr(ex, "OPTIMIZATION_MAX_STEPS", 1)
    t = ExcitedStates(preset="cis-sto3g", n_roots=3, n_conformers=1, seed=7, geometry_optimization="pbe-svp")
    with pytest.raises(ex.ExcitedStateError, match="did not converge|optimization failed"):
        t.run([Candidate(name="x", smiles="CC(=O)N")], {})
    assert "x" not in t.spectra


# ---- band rule and the calibrated floor -------------------------------------------------------------------------

CALIBRATED = dict(
    preset="tda-b3lyp-svp", n_roots=12, band="first", f_bright=0.1, geometry_optimization="pbe-svp", solvent="ethanol"
)


def test_first_band_takes_the_lowest_energy_bright_root_not_the_brightest():
    # a dark root (2.2 eV), the visible pi->pi* (2.6 eV, f 0.4) and a brighter UV band (4.2 eV, f 0.9)
    spec = Spectrum(energies_eV=(2.2, 2.6, 4.2), oscillator_strengths=(0.001, 0.4, 0.9))
    assert absorption_max(spec, f_bright=0.1, rule="brightest")[1] == pytest.approx(4.2)
    assert absorption_max(spec, f_bright=0.1, rule="first")[1] == pytest.approx(2.6)
    # f_bright decides what counts as bright: at 0.5 the first bright root is the UV one
    assert absorption_max(spec, f_bright=0.5, rule="first")[1] == pytest.approx(4.2)
    with pytest.raises(ValueError, match="rule must be"):
        absorption_max(spec, rule="reddest")


def test_band_is_opt_in_and_part_of_the_identity():
    base = ExcitedStates(preset="tda-b3lyp-svp")
    assert "band" not in base.settings() and "+band" not in base.method_tier()["id"]  # earlier records unchanged
    first = ExcitedStates(preset="tda-b3lyp-svp", band="first")
    assert first.settings()["band"] == "first" and first.method_tier()["id"].endswith("+band[first]")
    with pytest.raises(ValueError, match="band must be"):
        ExcitedStates(preset="tda-b3lyp-svp", band="reddest")


def test_the_calibrated_calculation_has_a_measured_floor_and_every_variant_does_not():
    t = ExcitedStates(**CALIBRATED)
    assert t.systematic_floor("lambda_max_nm") == pytest.approx(31.0)
    assert t.systematic_floor("S1_eV") is None  # only the band was compared against experiment
    variants = [
        {"geometry_optimization": "none"},
        {"band": "brightest"},
        {"f_bright": 0.01},
        {"solvent": None},
        {"n_roots": 6},
        {"preset": "tda-camb3lyp-svp"},
        {"solvent_response": "equilibrium"},
        {"conformer_weighting": "mmff-boltzmann"},
    ]
    for change in variants:
        assert ExcitedStates(**{**CALIBRATED, **change}).systematic_floor("lambda_max_nm") is None, change


def test_a_cut_on_the_calibrated_tier_uses_its_floor():
    from smeltery.funnel import UnmeasuredFloorError, cut
    from smeltery.model import Measurement

    m = {k: Measurement(v, 0.0, 1, (v,), "nm") for k, v in {"a": 450.0, "b": 470.0, "c": 520.0}.items()}
    res = cut(m, keep=1, tier=ExcitedStates(**CALIBRATED), quantity="lambda_max_nm")
    assert res.floor == pytest.approx(31.0)
    assert res.groups == [["a", "b"], ["c"]]  # 20 nm apart is inside the floor; 50 nm is not
    with pytest.raises(UnmeasuredFloorError):
        cut(m, keep=1, tier=ExcitedStates(preset="tda-b3lyp-svp"), quantity="lambda_max_nm")


def test_record_reports_the_band_rule_it_used():
    from smeltery.excited import ABSORPTION_MAX_RULES

    t = ExcitedStates(**CALIBRATED)
    cand = Candidate(name="x", smiles="C=O")
    spec = Spectrum((2.6, 4.2), (0.4, 0.9))
    cand.per_pose["lambda_max_nm"] = [absorption_max(spec, t.window_nm, t.f_bright, t.band)[0]]
    rec = er.from_candidate(cand, t, [spec])
    assert rec["provenance"]["absorption_max_rule"] == ABSORPTION_MAX_RULES["first"]
