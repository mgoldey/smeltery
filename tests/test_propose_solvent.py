"""Solvent features: the table, the featurisation, mixed-solvent label sets, and a Δ-model that learns the move from a
vacuum calculation to a measurement in solution."""

from __future__ import annotations

import numpy as np
import pytest

from smeltery.al import ScoredCandidate
from smeltery.propose import GaussianProcess, GPProposer
from smeltery.propose import labelsets as ls
from smeltery.propose import solvent as sv
from smeltery.propose.evaluate import cross_validate
from smeltery.propose.features import featurize, stack
from smeltery.propose.multifidelity import DeltaSurrogate

PARENT = "c1ccccc1C(=O)O"
EFFECT = {"F": 12.0, "Cl": -6.0, "Br": -9.0, "C": 3.0, "O": 7.0, "N": 15.0, "C#N": 10.0}


def _molecules():
    out, seen = [], set()
    for a, ea in EFFECT.items():
        for b, eb in EFFECT.items():
            smi = f"{'N#C' if a == 'C#N' else a}c1ccc({b})cc1"
            if ls.canonical(smi) not in seen:
                seen.add(ls.canonical(smi))
                out.append((smi, ea + eb))
    return out


# ---- the table -------------------------------------------------------------------------------------------------


def test_vacuum_is_the_origin_and_water_is_the_top_of_the_polarity_scale():
    assert np.array_equal(sv.vector("vacuum"), np.zeros(6)) and np.array_equal(sv.vector(None), np.zeros(6))
    assert sv.vector("water")[2] == pytest.approx(1.0)  # ET_N of water is 1 by definition
    assert sv.resolve("hexane").vector()[2] < 0.05  # and a hydrocarbon is near the TMS end of the scale


def test_polarity_orders_the_solvents_as_chemistry_does():
    f = lambda n: sv.vector(n)  # noqa: E731
    assert f("water")[0] > f("acetonitrile")[0] > f("toluene")[0] > f("hexane")[0]  # reaction-field function
    assert f("methanol")[3] > 0.5 > f("acetonitrile")[3] and f("dmso")[3] == 0.0  # H-bond donors
    assert f("dmso")[4] > f("dichloromethane")[4]  # H-bond acceptors


def test_names_are_forgiving_but_an_unknown_solvent_is_an_error_not_a_guess():
    assert sv.resolve("MeCN") is sv.resolve(" Acetonitrile ") and sv.resolve("DCM").name == "dichloromethane"
    with pytest.raises(sv.UnknownSolvent, match="known"):
        sv.resolve("1-butyl-3-methylimidazolium")
    assert sv.is_known("THF") and not sv.is_known("dinitrogen tetroxide")


def test_registering_a_solvent_is_explicit_and_replacing_one_needs_override():
    custom = sv.Solvent("test fluorous", 1.9, 1.27, 31.0, 0.0, 0.0, -0.4)
    try:
        sv.register(custom)
        assert sv.vector("Test Fluorous").shape == (6,)
        with pytest.raises(ValueError, match="override"):
            sv.register(custom)
        sv.register(sv.Solvent("test fluorous", 2.0, 1.27, 31.0, 0.0, 0.0, -0.4), override=True)
        assert sv.resolve("test fluorous").eps == 2.0
    finally:
        sv.SOLVENTS.pop("test fluorous", None)


# ---- features and the proposer -----------------------------------------------------------------------------------


def test_featurize_appends_solvent_features_only_when_asked():
    plain = featurize("Fc1ccccc1C(=O)O", PARENT)
    mecn = featurize("Fc1ccccc1C(=O)O", PARENT, solvent="MeCN")
    assert plain.descriptors.shape == (3,) and mecn.descriptors.shape == (9,)
    assert np.array_equal(mecn.descriptors[:3], plain.descriptors)
    assert np.array_equal(mecn.descriptors[3:], sv.vector("acetonitrile"))
    assert np.array_equal(plain.fingerprint, mecn.fingerprint)


def test_a_proposer_with_a_solvent_still_proposes_and_one_solvent_changes_nothing_in_the_gp():
    rows = _molecules()
    hist = [
        ScoredCandidate(smiles=s, name=s, score=400.0 + e, uncertainty=1.0, n_poses=3, iteration=0)
        for s, e in rows[:10]
    ]
    pool = [s for s, _ in rows]
    a = GPProposer(parent_smiles=PARENT, candidates=pool, seed=0)
    b = GPProposer(parent_smiles=PARENT, candidates=pool, seed=0, solvent="acetonitrile")
    assert a.propose(hist, 4) == b.propose(hist, 4)  # constant columns standardise away
    assert b._feat(pool[0]).descriptors.shape == (9,)
    cv = cross_validate(hist, lambda: GaussianProcess(), parent_smiles=PARENT, k=3, seed=0, solvent="water")
    assert cv.metrics["n"] == 10


# ---- label sets with solvents ----------------------------------------------------------------------------------


def test_the_same_dye_in_two_solvents_is_two_points_and_unknown_solvents_are_counted_not_lost_silently():
    rows = [
        ("CCO", 300.0, None, "MeCN"),
        ("OCC", 304.0, None, "acetonitrile"),  # a repeat of the first, in the same solvent
        ("CCO", 320.0, None, "water"),
        ("CCN", 200.0, None, "unobtainium"),
        ("CCC", 100.0, None),  # no solvent stated
    ]
    s = ls.make_labelset(rows)
    assert len(s) == 3 and s.n_duplicates_merged == 1 and s.n_unknown_solvent == 1
    assert s.unknown_solvents == ("unobtainium",)
    by = {(m, so): v for m, so, v in zip(s.smiles, s.solvent, s.y, strict=True)}
    assert (
        by[(ls.canonical("CCO"), "acetonitrile")] == pytest.approx(302.0)
        and by[(ls.canonical("CCO"), "water")] == 320.0
    )
    assert None in s.solvent
    other = ls.make_labelset([r for r in rows if r[3:] != ("water",)])
    assert s.sha256 != other.sha256 and ls.make_labelset(list(reversed(rows))).sha256 == s.sha256


def test_load_labels_reads_the_solvent_column(tmp_path):
    p = tmp_path / "x.csv"
    p.write_text("smiles,lmax,solvent\nCCO,300,MeCN\nCCO,320,water\n")
    s = ls.load_labels(p, value_col="lmax", solvent_col="solvent")
    assert sorted(s.solvent) == ["acetonitrile", "water"]


# ---- learning the solvent ---------------------------------------------------------------------------------------


def test_a_model_given_solvent_features_learns_a_solvent_shift_that_one_without_them_cannot():
    rows = _molecules()
    solvents = ["hexane", "toluene", "dichloromethane", "acetonitrile", "water", "methanol"]
    shift = lambda name: 40.0 * sv.vector(name)[2] + 10.0 * sv.vector(name)[5]  # noqa: E731
    train, test = [], []
    for i, (smi, e) in enumerate(rows):
        for so in solvents:
            (test if (i + solvents.index(so)) % 4 == 0 else train).append((smi, so, 400.0 + e + shift(so)))

    def design(points, with_solvent):
        F, D = stack([featurize(s, PARENT, solvent=so if with_solvent else None) for s, so, _ in points])
        return F, D, np.array([y for *_, y in points]), [s for s, *_ in points]

    err = {}
    for with_solvent in (True, False):
        F, D, y, smi = design(train, with_solvent)
        Ft, Dt, yt, smit = design(test, with_solvent)
        m = GaussianProcess(noise_floor=1.0).fit(F, D, y, np.full(len(y), 1.0), smi)
        err[with_solvent] = np.abs(m.predict(Ft, Dt, smit)[0] - yt).mean()
    assert err[True] < 0.5 * err[False]


def test_the_delta_model_learns_vacuum_to_solution_and_asks_the_base_in_vacuum():
    rows = _molecules()
    vac = lambda e: 380.0 + 0.9 * e  # noqa: E731 - the calculation, in vacuum
    sol = lambda e: 420.0 + e  # noqa: E731 - the measurement, in acetonitrile
    d = DeltaSurrogate(base=GaussianProcess(noise_floor=1.0), parent_smiles=PARENT)
    d.set_lower([s for s, _ in rows[:22]], [vac(e) for _, e in rows[:22]], [1.0] * 22, "vacuum")
    held = rows[22:]  # measured molecules the calculation has NOT seen
    hist = held[:4]
    F, D = stack([featurize(s, PARENT, solvent="acetonitrile") for s, _ in hist])
    d.fit(F, D, [sol(e) for _, e in hist], [1.0] * 4, [s for s, _ in hist])
    assert d.n_paired_ == 0 and d._ask == "vacuum"
    q = held[4:]
    Fq, Dq = stack([featurize(s, PARENT, solvent="acetonitrile") for s, _ in q])
    mean, sd = d.predict(Fq, Dq, [s for s, _ in q])
    assert np.abs(mean - [sol(e) for _, e in q]).mean() < 6.0 and (sd > 0).all()


def test_a_lower_level_in_several_solvents_must_say_which_the_base_answers_for():
    rows = _molecules()[:6]
    d = DeltaSurrogate(base=GaussianProcess(), parent_smiles=PARENT)
    d.set_lower([s for s, _ in rows], [1.0 * i for i in range(6)], None, ["water", "hexane"] * 3)
    F, D = stack([featurize(rows[0][0], PARENT)])
    with pytest.raises(ValueError, match="which the base answers for"):
        d.fit(F, D, [1.0], None, [rows[0][0]])
    d.base_solvent = "water"
    d.fit(F, D, [1.0], None, [rows[0][0]])  # now it is unambiguous
    assert d._ask == "water"
