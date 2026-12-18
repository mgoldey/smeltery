"""The excited-state method table, ΔSCF, broadening and the loop objective -- all without RDKit or ferric.

The method dispatch is exercised against a fake ferric module that records what it was called with and returns
energies from a toy orbital model, so the tests pin the contract (which ferric call, which arguments, which
quantities, the Ziegler arithmetic, the refusals), not any number a real calculation would give. Real runs on
ferric are in tests/test_excited.py.
"""

from __future__ import annotations

import math
import sys
import types

import numpy as np
import pytest

from smeltery import al, excited, excited_methods
from smeltery.excited import QUANTITIES, ExcitedStateError, ExcitedStates, Spectrum, broadened_spectrum
from smeltery.excited_methods import (
    FAMILIES,
    METHODS,
    DeltaScfError,
    ExcitedMethodUnavailable,
    delta_scf_excitations,
    delta_scf_start_densities,
    resolve,
    ziegler_singlet,
)
from smeltery.model import Candidate, Pose

# ---- the method table ------------------------------------------------------------------------------------------


def test_every_family_the_user_named_has_an_implemented_method():
    assert FAMILIES == ("tddft", "rpa", "cis", "gw-bse", "delta-scf")
    for family in FAMILIES:
        assert any(m.implemented for m in excited_methods.by_family(family)), family


def test_the_table_quantities_are_the_tiers_quantities():
    assert set(excited_methods.ALL_QUANTITIES) == set(QUANTITIES)
    assert excited.METHODS == excited_methods.implemented_methods()


@pytest.mark.parametrize("name", ["drpa", "bse"])
def test_drpa_and_bse_are_implemented_and_resolve(name):
    assert METHODS[name].implemented and not METHODS[name].why_unimplemented
    assert METHODS[name].ferric_call
    assert resolve(name) is METHODS[name]
    assert name in excited.METHODS
    assert ExcitedStates(method=name, basis="sto-3g").method == name


def test_tier_ids_separate_drpa_bse_from_casida_and_bse_tda():
    ids = {
        n: ExcitedStates(method=n, basis="sto-3g").method_tier()["id"]
        for n in ("casida", "rpa", "drpa", "bse-tda", "bse")
    }
    assert ids["rpa"] == ids["casida"] and len(set(ids.values())) == 4
    assert ids["drpa"] == "drpa-hf/sto-3g"
    assert ids["bse"] == "bse-g0w0@hf/sto-3g"


class _OldFerric:
    """A ferric that predates both methods."""

    __version__ = "0.0.0"

    @staticmethod
    def run_tddft(mol, bs, aux, functional=None, n_roots=3, method="tda"):
        raise AssertionError("must be refused before running")


def test_a_ferric_without_the_methods_is_refused_with_a_clear_message():
    with pytest.raises(ExcitedMethodUnavailable, match="no run_bse_full"):
        excited_methods.ferric_feature(_OldFerric, "run_bse_full")
    with pytest.raises(ExcitedMethodUnavailable, match=r"takes no kernel="):
        excited_methods.ferric_feature(_OldFerric, "run_tddft", "kernel")
    assert excited_methods.ferric_feature(_OldFerric, "run_tddft") is _OldFerric.run_tddft


def test_an_unknown_method_lists_the_known_ones():
    with pytest.raises(ValueError, match="known"):
        ExcitedStates(method="eom-ccsd")


@pytest.mark.parametrize("name", ["cis", "rpa", "drpa"])
def test_hf_reference_methods_refuse_a_functional(name):
    with pytest.raises(ValueError, match="no functional"):
        ExcitedStates(method=name, functional="b3lyp")


def test_solvent_only_on_linear_response_methods_that_support_it():
    for name in ("tda", "casida", "cis", "rpa", "bse-tda", "bse"):
        assert ExcitedStates(method=name, solvent="water").method_tier()["solvent"]["solvent"] == "water"
    for name in ("drpa", "delta-scf"):
        with pytest.raises(ValueError, match="no implicit-solvent response"):
            ExcitedStates(method=name, solvent="water")


def test_same_calculation_same_tier_id_and_the_asked_name_is_kept():
    cis, tda = ExcitedStates(method="cis", basis="sto-3g"), ExcitedStates(method="tda", basis="sto-3g")
    rpa, cas = ExcitedStates(method="rpa", basis="sto-3g"), ExcitedStates(method="casida", basis="sto-3g")
    assert cis.method_tier()["id"] == tda.method_tier()["id"] == "tda-hf/sto-3g"
    assert rpa.method_tier()["id"] == cas.method_tier()["id"] == "casida-hf/sto-3g"
    assert cis.method_tier()["method"] == "cis" and cis.method_tier()["family"] == "cis"
    assert rpa.method_tier()["family"] == "rpa"
    assert ExcitedStates(method="tda", functional="b3lyp").method_tier()["id"] == "tda-b3lyp/def2-svp"
    assert ExcitedStates(method="bse-tda").method_tier()["id"] == "bse-tda-g0w0@hf/def2-svp"


def test_delta_scf_tier_shape():
    t = ExcitedStates(preset="delta-scf-b3lyp-svp")
    mt = t.method_tier()
    assert mt["id"] == "delta-scf-b3lyp/def2-svp" and mt["family"] == "delta-scf"
    assert mt["n_roots"] is None and mt["transition"] == [0, 0] and t.auxbasis is None
    assert t.produces() == {"S1_eV": "eV"}
    assert t.systematic_floor("S1_eV") is None
    with pytest.raises(KeyError):
        t.systematic_floor("lambda_max_nm")  # no oscillator strength, so no absorption maximum
    other = ExcitedStates(method="delta-scf", delta_scf_transition=(1, 0))
    assert other.method_tier()["id"] != ExcitedStates(method="delta-scf").method_tier()["id"]
    with pytest.raises(ValueError, match="for method delta-scf"):
        ExcitedStates(method="tda", delta_scf_transition=(1, 0))
    with pytest.raises(ValueError, match=">= 0"):
        ExcitedStates(method="delta-scf", delta_scf_transition=(-1, 0))


def test_every_root_method_produces_every_quantity_and_floors_stay_unmeasured():
    for name in excited_methods.implemented_methods():
        t = ExcitedStates(method=name)
        for q in t.produces():
            assert t.systematic_floor(q) is None  # never guessed
        if METHODS[name].states == "roots":
            assert t.produces() == QUANTITIES


# ---- ΔSCF arithmetic -------------------------------------------------------------------------------------------


def test_start_densities_promote_one_beta_electron_for_mixed_and_one_alpha_for_triplet():
    c = np.eye(5)  # orbitals are AOs: a density's diagonal is the occupation
    d = delta_scf_start_densities(c, nocc=2)
    da, db = d["mixed"]
    assert np.diag(da).tolist() == [1, 1, 0, 0, 0] and np.diag(db).tolist() == [1, 0, 1, 0, 0]
    ta, tb = d["triplet"]
    assert np.diag(ta).tolist() == [1, 1, 1, 0, 0] and np.diag(tb).tolist() == [1, 0, 0, 0, 0]
    da, db = delta_scf_start_densities(c, nocc=2, transition=(1, 2))["mixed"]  # HOMO-1 -> LUMO+2
    assert np.diag(db).tolist() == [0, 1, 0, 0, 1]
    with pytest.raises(ValueError, match="outside"):
        delta_scf_start_densities(c, nocc=2, transition=(2, 0))
    with pytest.raises(ValueError, match="outside"):
        delta_scf_start_densities(c, nocc=2, transition=(0, 3))


def test_ziegler_purification_and_collapse():
    assert ziegler_singlet(-2.2, -2.25) == pytest.approx(-2.15)
    s1, t1 = delta_scf_excitations(-3.0, -2.2, -2.25)
    assert s1 == pytest.approx(0.85) and t1 == pytest.approx(0.75)
    with pytest.raises(DeltaScfError, match="collapsed"):
        delta_scf_excitations(-3.0, -3.0 + 1e-4, -2.25)


# ---- dispatch against a fake ferric ----------------------------------------------------------------------------

EPS = np.array([-1.0, -0.5, 0.3, 0.8])  # toy orbital energies, Hartree; 4 electrons, 2 doubly occupied
K = 0.05  # toy exchange stabilisation of the triplet


class _Res:
    def __init__(self, energy, converged=True, c=None):
        self.energy, self.converged, self._c = energy, converged, c

    def mo_coefficients(self):
        return self._c


def make_fake_ferric(calls: list, collapse: bool = False, converged: bool = True):
    f = types.SimpleNamespace()

    class Molecule:
        def __init__(self, xyz, charge, multiplicity):
            self.xyz, self.charge, self.multiplicity = xyz, charge, multiplicity

        @staticmethod
        def from_xyz_string(xyz, charge=0, multiplicity=1):
            return Molecule(xyz, charge, multiplicity)

    class BasisSet:
        @staticmethod
        def bundled(name):
            return f"basis:{name}"

    class AoIntegrals:
        def __init__(self, mol, basis):
            self.nelec = 4

    def ground(mol, basis, functional=None):
        calls.append(("ground", functional))
        return _Res(2 * float(EPS[:2].sum()), converged, np.eye(4))

    def open_shell(kind):
        def run(mol, basis, functional=None, dm0=None, mom_reference=None):
            calls.append((kind, functional, mol.multiplicity, mom_reference))
            if collapse:
                return _Res(2 * float(EPS[:2].sum()), converged)
            na, nb = np.diag(dm0[0]), np.diag(dm0[1])
            e = float(EPS @ na + EPS @ nb) - (K if mol.multiplicity == 3 else 0.0)
            return _Res(e, converged)

        return run

    def run_tddft(mol, bs, aux, functional=None, n_roots=3, method="tda", **kw):
        calls.append(("run_tddft", method, functional, aux, kw))
        return types.SimpleNamespace(excitation_energies=[0.1, 0.11], oscillator_strengths=[0.0, 0.5])

    f.Molecule, f.BasisSet, f.AoIntegrals = Molecule, BasisSet, AoIntegrals
    f.run_rhf = lambda mol, basis: ground(mol, basis)
    f.run_dft = lambda mol, basis, functional=None: ground(mol, basis, functional)
    f.run_uhf = open_shell("run_uhf")
    f.run_uks = open_shell("run_uks")
    f.run_tddft = run_tddft
    return f


def _cand():
    pose = Pose(("H", "H"), np.array([[0.0, 0.0, 0.0], [0.0, 0.0, 0.74]]))
    return Candidate(name="h2", smiles="[H][H]", poses=[pose, pose])


@pytest.fixture
def fake(monkeypatch):
    calls: list = []
    monkeypatch.setattr(excited, "_net_charge", lambda smiles: 0)  # RDKit-free

    def install(**kw):
        monkeypatch.setitem(sys.modules, "ferric", make_fake_ferric(calls, **kw))
        return calls

    return install


@pytest.mark.parametrize(
    ("functional", "ground", "unrestricted"), [(None, "ground", "run_uhf"), ("b3lyp", "ground", "run_uks")]
)
def test_delta_scf_runs_ground_mixed_and_triplet_with_mom_and_writes_s1_only(fake, functional, ground, unrestricted):
    calls = fake()
    t = ExcitedStates(method="delta-scf", functional=functional, basis="sto-3g")
    cand = _cand()
    t.run([cand])
    per_conformer = calls[:3]
    assert per_conformer[0] == (ground, functional)
    assert per_conformer[1] == (unrestricted, functional, 1, "initial")  # the Ms = 0 mixed state
    assert per_conformer[2] == (unrestricted, functional, 3, "initial")  # the triplet
    # ground -3.0, mixed -2.2, triplet -2.25 Ha -> S1 = 2(-2.2) - (-2.25) - (-3.0) = 0.85 Ha
    s1_ev = 0.85 * excited.HARTREE_TO_EV
    assert cand.per_pose["S1_eV"] == pytest.approx([s1_ev, s1_ev])
    for q in ("lambda_max_nm", "E_max_eV", "f_max", "f_S1"):
        assert all(math.isnan(v) for v in cand.per_pose[q]), q
    detail = t.delta_scf["h2"]
    assert len(detail) == 2 and detail[0]["T1_eV"] == pytest.approx(0.75 * excited.HARTREE_TO_EV)
    t.run([cand])  # a rerun replaces, not appends
    assert len(t.delta_scf["h2"]) == 2


def test_delta_scf_collapse_and_nonconvergence_name_the_conformer(fake):
    fake(collapse=True)
    with pytest.raises(ExcitedStateError, match="h2 pose 0: delta-scf failed: .*collapsed"):
        ExcitedStates(method="delta-scf").run([_cand()])
    fake(converged=False)
    with pytest.raises(ExcitedStateError, match="did not converge"):
        ExcitedStates(method="delta-scf").run([_cand()])


@pytest.mark.parametrize(
    ("functional", "solver", "missing"),
    [(None, "run_uhf", "dm0 and mom_reference"), ("b3lyp", "run_uks", "mom_reference"), ("b3lyp", None, "run_uks")],
)
def test_delta_scf_refuses_a_ferric_without_its_keywords_before_any_scf(fake, functional, solver, missing):
    # rc10's run_uhf takes neither keyword and it has no run_uks; rc12's run_uks lacks mom_reference.
    calls = fake()
    f = sys.modules["ferric"]
    f.__version__ = "0.1.0rc10"
    if solver is None:
        del f.run_uks
    elif missing == "mom_reference":
        f.run_uks = lambda mol, basis, functional=None, dm0=None: None
    else:
        f.run_uhf = lambda mol, basis, max_iter=None: None
    with pytest.raises(ExcitedStateError, match=f"delta-scf failed: .*{missing}.*0.1.0rc10"):
        ExcitedStates(method="delta-scf", functional=functional).run([_cand()])
    assert calls == []


@pytest.mark.parametrize(
    ("name", "ferric_method"), [("cis", "tda"), ("rpa", "casida"), ("tda", "tda"), ("casida", "casida")]
)
def test_linear_response_methods_call_run_tddft_with_ferrics_method(fake, name, ferric_method):
    calls = fake()
    cand = _cand()
    ExcitedStates(method=name, basis="sto-3g").run([cand])
    _, method, functional, aux, kw = calls[0]
    assert method == ferric_method and functional is None and aux == "basis:def2-universal-jkfit" and kw == {}
    assert cand.per_pose["S1_eV"][0] == pytest.approx(0.1 * excited.HARTREE_TO_EV)
    assert cand.per_pose["f_max"][0] == pytest.approx(0.5)


# ---- broadening ------------------------------------------------------------------------------------------------


def test_broadened_spectrum_peaks_at_the_root_and_integrates_to_f():
    e = 2.5
    spec = Spectrum((e,), (0.8,))
    lam = excited.HC_EV_NM / e
    grid = np.linspace(300.0, 900.0, 6001)
    band = broadened_spectrum([spec], grid, fwhm_eV=0.3)
    assert grid[int(np.argmax(band))] == pytest.approx(lam, abs=0.2)
    # area in energy is f: integrate over the energies of the grid
    energies = excited.HC_EV_NM / grid
    order = np.argsort(energies)
    area = np.trapezoid(band[order], energies[order])
    assert area == pytest.approx(0.8, rel=1e-3)
    # two conformers average; a NaN oscillator strength (ΔSCF) adds nothing
    both = broadened_spectrum([spec, Spectrum((e,), (math.nan,))], grid, fwhm_eV=0.3)
    assert np.allclose(both, band / 2)
    assert not broadened_spectrum([], grid).any()
    with pytest.raises(ValueError):
        broadened_spectrum([spec], grid, fwhm_eV=0.0)


# ---- the loop objective ----------------------------------------------------------------------------------------


def test_objective_defaults_to_the_known_direction_else_the_loops_min():
    assert al.Objective.for_quantity("paired_ddE").is_identity
    # no known direction: the loop's lower-is-better contract, as before objectives existed
    assert al.Objective.for_quantity("lambda_max_nm").is_identity
    with pytest.raises(al.AlError, match="--direction"):
        al.Objective.for_quantity("lambda_max_nm", "up")
    with pytest.raises(al.AlError, match="not both"):
        al.Objective.for_quantity("lambda_max_nm", "max", 580.0)
    with pytest.raises(al.AlError):
        al.Objective.for_quantity("lambda_max_nm", target=math.nan)


def test_objective_scores_are_lower_is_better():
    up = al.Objective.for_quantity("lambda_max_nm", "max")
    near = al.Objective.for_quantity("lambda_max_nm", target=580.0)
    assert up.score(600.0) < up.score(500.0)
    assert near.score(575.0) == pytest.approx(5.0) and near.score(590.0) == pytest.approx(10.0)
    assert up.score(None) is None and math.isnan(up.score(math.nan))


def test_scores_for_applies_the_objective_and_keeps_the_value():
    record = {"results": {"lambda_max_nm": {"a": {"mean": 600.0, "sem": 4.0, "n": 2}, "b": {"mean": 520.0}}}}
    smiles = {"a": "C", "b": "CC"}
    obj = al.Objective.for_quantity("lambda_max_nm", target=580.0)
    rows = al._scores_for(record, ["a", "b"], 0, smiles, "lambda_max_nm", obj)
    assert [r.score for r in rows] == pytest.approx([20.0, 60.0])
    assert [r.value for r in rows] == [600.0, 520.0] and rows[0].uncertainty == 4.0
    plain = al._scores_for({"results": {"paired_ddE": {"a": {"mean": -1.0}}}}, ["a"], 0, smiles)
    assert plain[0].score == -1.0 and plain[0].value is None
    with pytest.raises(al.AlError, match="objective is on"):
        al._scores_for(record, ["a"], 0, smiles, "paired_ddE", obj)


def test_manifest_carries_the_objective_only_when_it_is_not_the_default():
    base = dict(loop="x", reference={}, proposer={}, target="t", budget_cpu_h=None)
    assert "objective" not in al.LoopManifest(**base).to_dict()
    obj = al.Objective.for_quantity("lambda_max_nm", "max").as_dict()
    assert al.LoopManifest(**base, objective=obj).to_dict()["objective"] == obj
    row = al._candidate_row(
        al.ScoredCandidate("C", "a", -600.0, 4.0, 2, 0, value=600.0), al.Objective.for_quantity("x", "max")
    )
    assert row["value"] == 600.0 and row["score"] == -600.0
    plain = al._candidate_row(al.ScoredCandidate("C", "a", -1.0, 0.1, 2, 0), al.Objective())
    assert "value" not in plain


# ---- ferric 0.1.0rc15's BSE options: a Kohn-Sham start, the Davidson solver, PCM solvent ----------------------


class _BseResult:
    omega = [0.20, 0.25, 0.30]
    oscillator_strength = [0.1, 0.0, 0.4]


class _Rc15Ferric:
    """Records the keywords each BSE call was given; takes every rc15 keyword."""

    __version__ = "0.1.0rc15"
    calls: list = []

    class Molecule:
        @staticmethod
        def from_xyz_string(xyz, charge=0):
            return xyz

    @classmethod
    def run_bse_tda(
        cls, mol, bs, aux, xc=None, solver=None, n_roots=None, solvent=None, pcm_solvation="nonequilibrium",
        pcm_eps_optical=None, pcm_state_specific=False, pcm_full_self_energy=False,
    ):  # fmt: skip
        cls.calls.append({k: v for k, v in locals().items() if k not in ("cls", "mol", "bs", "aux")})
        return _BseResult()

    run_bse_full = run_bse_tda


class _Rc14Ferric(_Rc15Ferric):
    __version__ = "0.1.0rc14"

    @classmethod
    def run_bse_tda(cls, mol, bs, aux):
        raise AssertionError("must be refused before running")


def _bse(ferric, **kw):
    from smeltery.model import Pose

    t = ExcitedStates(method="bse-tda", basis="sto-3g", n_roots=2, **kw)
    ferric.calls.clear()
    pose = Pose(("H", "H"), np.array([[0.0, 0.0, 0.0], [0.0, 0.0, 0.74]]))
    return t, t._one(ferric, pose, "bs", "aux", 0, "h2 pose 0")


def test_the_default_bse_passes_nothing_new_so_an_rc14_ferric_still_runs_it():
    _, sp = _bse(_Rc15Ferric)
    assert _Rc15Ferric.calls == [
        {"xc": None, "solver": None, "n_roots": None, "solvent": None, "pcm_solvation": "nonequilibrium",
         "pcm_eps_optical": None, "pcm_state_specific": False, "pcm_full_self_energy": False}
    ]  # fmt: skip
    assert len(sp.energies_eV) == 2


def test_the_rc15_options_reach_ferric():
    rc15 = {"functional": "pbe0", "bse_solver": "davidson", "solvent": "water"}
    t, _ = _bse(_Rc15Ferric, **rc15, bse_solvent_model="state-specific-cohsex")
    (call,) = _Rc15Ferric.calls
    assert call["xc"] == "pbe0" and call["solver"] == "davidson" and call["n_roots"] == 2
    assert call["solvent"] == "water" and call["pcm_state_specific"] and call["pcm_full_self_energy"]
    assert t.method_tier()["id"] == "bse-tda-g0w0@pbe0/sto-3g+pcm[water,nonequilibrium,state-specific-cohsex]"
    assert t.settings()["bse_solver"] == "davidson"


@pytest.mark.parametrize(
    ("kw", "keyword"),
    [({"functional": "pbe0"}, "xc"), ({"bse_solver": "davidson"}, "solver"), ({"solvent": "water"}, "solvent")],
)
def test_an_rc14_ferric_is_refused_by_the_feature_it_lacks(kw, keyword):
    with pytest.raises(ExcitedMethodUnavailable, match=rf"0.1.0rc14's run_bse_tda takes no {keyword}="):
        _bse(_Rc14Ferric, **kw)


def test_the_bse_options_are_refused_where_they_mean_nothing():
    with pytest.raises(ValueError, match="for methods bse-tda and bse"):
        ExcitedStates(method="tda", bse_solver="davidson")
    with pytest.raises(ValueError, match="needs solvent"):
        ExcitedStates(method="bse", bse_solvent_model="state-specific")
    with pytest.raises(ValueError, match="bse_solver must be"):
        ExcitedStates(method="bse", bse_solver="lanczos")


def test_the_bse_defaults_leave_earlier_records_unchanged():
    t = ExcitedStates(method="bse", basis="sto-3g")
    assert "bse_solver" not in t.settings()
    assert t.method_tier()["id"] == "bse-g0w0@hf/sto-3g"
    assert "bse_model" not in ExcitedStates(preset="cis-sto3g", solvent="water").settings()["solvent"]
