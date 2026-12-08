"""Multi-fidelity (Δ) learning and the label sets that feed it and pretraining."""

from __future__ import annotations

import math

import numpy as np
import pytest

from smeltery.al import ScoredCandidate
from smeltery.propose import GaussianProcess, GPProposer
from smeltery.propose import labelsets as ls
from smeltery.propose.evaluate import cross_validate
from smeltery.propose.features import featurize, stack
from smeltery.propose.multifidelity import DeltaSurrogate, chain

PARENT = "c1ccccc1C(=O)O"
EFFECT = {"F": 12.0, "Cl": -6.0, "Br": -9.0, "C": 3.0, "O": 7.0, "N": 15.0, "C#N": 10.0}


def _molecules():
    """Para-disubstituted benzenes; the label is additive in the substituents."""
    out = []
    for a, ea in EFFECT.items():
        for b, eb in EFFECT.items():
            pa = "N#C" if a == "C#N" else a
            out.append((f"{pa}c1ccc({b})cc1", ea + eb))
    seen, unique = set(), []
    for smi, e in out:  # (a, b) and (b, a) are the same molecule
        if ls.canonical(smi) not in seen:
            seen.add(ls.canonical(smi))
            unique.append((smi, e))
    return unique


def _high(smi_effect):
    return 400.0 + smi_effect


def _low(smi_effect, shift=-35.0):
    """The cheap tier: the same trend with a large systematic offset and a small distortion."""
    return 400.0 + shift + 0.9 * smi_effect


def _history(rows, fn):
    return [ScoredCandidate(smiles=s, name=s, score=fn(e), uncertainty=1.0, n_poses=3, iteration=0) for s, e in rows]


def test_a_correction_from_a_cheap_tier_beats_learning_the_costly_tier_alone():
    rows = _molecules()
    rng = np.random.default_rng(0)
    order = rng.permutation(len(rows))
    high_rows = [rows[i] for i in order[:10]]  # only ten costly labels
    low_rows = [rows[i] for i in order]  # but the cheap tier has run on everything
    hist = _history(high_rows, _high)
    plain = cross_validate(hist, lambda: GaussianProcess(noise_floor=1.0), parent_smiles=PARENT, k=5, seed=0)

    def make():
        d = DeltaSurrogate(base=GaussianProcess(noise_floor=1.0), parent_smiles=PARENT)
        return d.set_lower([s for s, _ in low_rows], [_low(e) for _, e in low_rows], [1.0] * len(low_rows))

    delta = cross_validate(hist, make, parent_smiles=PARENT, k=5, seed=0)
    assert delta.metrics["mae"] < 0.5 * plain.metrics["mae"]
    assert delta.metrics["nll"] < plain.metrics["nll"]


def test_a_paired_molecule_uses_the_difference_of_its_two_labels_directly():
    rows = _molecules()[:20]
    d = DeltaSurrogate(base=GaussianProcess(noise_floor=1.0), parent_smiles=PARENT)
    d.set_lower([s for s, _ in rows], [_low(e) for _, e in rows], [1.0] * 20)
    hist = _history(rows[:6], _high)
    F, D = stack([featurize(c.smiles, PARENT) for c in hist])
    d.fit(F, D, [c.score for c in hist], [1.0] * 6, [c.smiles for c in hist])
    assert d.n_paired_ == 6
    mean, sd = d.predict(F, D, [c.smiles for c in hist])
    assert np.abs(mean - [c.score for c in hist]).max() < 3.0 and (sd > 0).all()


def test_an_unpaired_top_point_uses_the_base_prediction_and_its_uncertainty():
    rows = _molecules()
    low, held = rows[:20], rows[20:26]
    d = DeltaSurrogate(base=GaussianProcess(noise_floor=1.0), parent_smiles=PARENT)
    d.set_lower([s for s, _ in low], [_low(e) for _, e in low], [1.0] * len(low))
    hist = _history(held, _high)
    F, D = stack([featurize(c.smiles, PARENT) for c in hist])
    d.fit(F, D, [c.score for c in hist], [1.0] * 6, [c.smiles for c in hist])
    assert d.n_paired_ == 0
    mean, _ = d.predict(F, D, [c.smiles for c in hist])
    assert np.abs(mean - [c.score for c in hist]).mean() < 5.0  # recovered the -35 nm offset from six labels


def test_it_needs_lower_labels_and_smiles_and_is_not_predictable_before_fit():
    d = DeltaSurrogate(base=GaussianProcess(), parent_smiles=PARENT)
    z = np.zeros((1, 4))
    with pytest.raises(ValueError, match="set_lower"):
        d.fit(z, z, [1.0], None, ["CC"])
    d.set_lower(["CC", "CCC"], [1.0, 2.0])
    with pytest.raises(ValueError, match="smiles"):
        d.fit(z, z, [1.0])
    with pytest.raises(ValueError, match="not fitted"):
        d.predict(z, z, ["CC"])


def test_three_levels_chain_cheap_to_mid_to_top():
    rows = _molecules()
    rng = np.random.default_rng(1)
    order = rng.permutation(len(rows))
    cheap = [(rows[i][0], 400.0 - 60.0 + 0.8 * rows[i][1], 1.0) for i in order]
    mid = [(rows[i][0], 400.0 - 20.0 + 0.95 * rows[i][1], 1.0) for i in order[:15]]
    top = _history([rows[i] for i in order[:6]], _high)
    levels = [
        ([c[0] for c in cheap], [c[1] for c in cheap], [1.0] * len(cheap)),
        ([m[0] for m in mid], [m[1] for m in mid], [1.0] * len(mid)),
    ]
    model = chain(levels, GaussianProcess(noise_floor=1.0), PARENT)
    F, D = stack([featurize(c.smiles, PARENT) for c in top])
    model.fit(F, D, [c.score for c in top], [1.0] * 6, [c.smiles for c in top])
    test = [rows[i] for i in order[20:]]
    Ft, Dt = stack([featurize(s, PARENT) for s, _ in test])
    mean, sd = model.predict(Ft, Dt, [s for s, _ in test])
    assert np.abs(mean - [_high(e) for _, e in test]).mean() < 6.0 and np.isfinite(sd).all()
    assert chain([], GaussianProcess(), PARENT).__class__ is GaussianProcess


def test_it_drops_into_the_proposer_and_its_config_is_recordable():
    from smeltery.propose.runrecord import identity

    rows = _molecules()
    d = DeltaSurrogate(base=GaussianProcess(noise_floor=1.0), parent_smiles=PARENT)
    d.set_lower([s for s, _ in rows], [_low(e) for _, e in rows], [1.0] * len(rows))
    prop = GPProposer(parent_smiles=PARENT, candidates=[s for s, _ in rows], surrogate=d, seed=0)
    hist = _history(rows[:8], _high)
    assert len(prop.propose(hist, 3)) == 3
    ident = identity(d)
    assert ident["class"] == "DeltaSurrogate" and ident["config"]["parent_smiles"] == PARENT
    assert "GaussianProcess" not in str(ident["config"]) or "kernel" in ident["config"]["base"]  # recursed, not repr'd


# ---- label sets ------------------------------------------------------------------------------------------------


def test_a_label_set_canonicalises_merges_repeats_and_counts_what_it_drops():
    rows = [
        ("OCC", 10.0, None),
        ("CCO", 12.0, None),
        ("CCN", 5.0, 0.5),
        ("not smiles", 1.0, None),
        ("CC", float("nan"), None),
    ]
    s = ls.make_labelset(rows)  # fmt: skip
    assert len(s) == 2 and s.n_unparseable == 1 and s.n_nonfinite == 1 and s.n_duplicates_merged == 1
    i = s.smiles.index(ls.canonical("CCO"))
    assert s.y[i] == pytest.approx(11.0) and s.sem[i] == pytest.approx(1.0)  # sem of the two repeats
    assert s.sem[s.smiles.index(ls.canonical("CCN"))] == 0.5


def test_a_label_set_hash_ignores_order_and_changes_with_a_value():
    a = ls.make_labelset([("CC", 1.0, None), ("CCC", 2.0, None)])
    b = ls.make_labelset([("CCC", 2.0, None), ("CC", 1.0, None)])
    c = ls.make_labelset([("CCC", 2.5, None), ("CC", 1.0, None)])
    assert a.sha256 == b.sha256 != c.sha256


def test_overlap_and_without_find_and_remove_leakage():
    pre = ls.make_labelset([("OCC", 1.0, None), ("CCC", 2.0, None), ("CCN", 3.0, None)])
    assert ls.overlap(pre.smiles, ["CCO", "c1ccccc1"]) == [ls.canonical("CCO")]
    clean = ls.without(pre, ["CCO"])
    assert len(clean) == 2 and ls.overlap(clean.smiles, ["OCC"]) == []


def test_load_labels_reads_a_csv(tmp_path):
    p = tmp_path / "x.csv"
    p.write_text("smiles,lmax,err\nCCO,300,2\nCCN,310,\n,,\n")
    s = ls.load_labels(p, value_col="lmax", sem_col="err")
    assert len(s) == 2 and math.isclose(s.y[s.smiles.index(ls.canonical("CCO"))], 300.0)


def test_excited_records_group_into_fidelity_levels_by_tier_with_the_lab_values_last():
    from smeltery import excited_record as er
    from smeltery.propose.multifidelity import levels_from_records

    def rec(smi, tier, value, lab=None):
        r = {
            "schema": er.SCHEMA,
            "smiles": smi,
            "name": smi,
            "method_tier": {"id": tier},
            "labels": {"lambda_max_nm": {"mean": value, "sem": 2.0, "n": 3}},
            "measured": dict(er.EMPTY_MEASURED),
        }
        if lab is not None:
            r["measured"] = {**er.EMPTY_MEASURED, "quantity": "lambda_max_nm", "value": lab, "sem": 1.0, "n": 2}
        return r

    recs = [
        rec("CCO", "cis-sto3g", 250.0),
        rec("CCN", "cis-sto3g", 260.0),
        rec("CCO", "tda-b3lyp-svp", 300.0, lab=310.0),
    ]
    levels = levels_from_records(recs, "lambda_max_nm", ["cis-sto3g", "tda-b3lyp-svp"])
    assert list(levels["cis-sto3g"][0]) == ["CCO", "CCN"] and levels["tda-b3lyp-svp"][1] == [300.0]
    assert levels["measured"] == (["CCO"], [310.0], [1.0])
    assert "measured" not in levels_from_records(recs, "lambda_max_nm", ["cis-sto3g"], measured=None)
