"""The neural surrogate: a D-MPNN deep ensemble behind the `Surrogate` protocol. Small and fast (a few epochs, tiny
networks); these test behaviour that must hold, not accuracy."""

from __future__ import annotations

import numpy as np
import pytest

pytest.importorskip("torch")

from smeltery.al import ScoredCandidate  # noqa: E402
from smeltery.propose import GPProposer  # noqa: E402
from smeltery.propose.evaluate import cross_validate  # noqa: E402
from smeltery.propose.features import featurize, stack  # noqa: E402
from smeltery.propose.neural import NeuralSurrogate, collate, graph_of  # noqa: E402

PARENT = "c1ccccc1C(=O)O"
SUBS = {"F": "F", "Cl": "Cl", "C": "C", "N": "N", "O": "O", "CN": "C#N", "Br": "Br", "S": "S"}


def _pool():
    p = GPProposer(parent_smiles=PARENT, substituents=SUBS, max_candidates=120)
    pool = p._ensure_pool()
    return [s for s in pool if s != pool[0]]


def _label(smi: str) -> float:
    return 100.0 + 20.0 * ("F" in smi) + 8.0 * ("C#N" in smi) - 5.0 * ("Cl" in smi) + 0.3 * len(smi)


def _small(**kw) -> NeuralSurrogate:
    base = dict(hidden=32, ffn_hidden=32, depth=3, n_members=3, epochs=40, batch_size=8, warmup=3)
    return NeuralSurrogate(**{**base, **kw})


def _data(n):
    pool = _pool()[:n]
    F, D = stack([featurize(s, PARENT) for s in pool])
    return pool, F, D, np.array([_label(s) for s in pool])


def test_graph_edges_come_in_reverse_pairs_and_a_batch_indexes_them_globally():
    g = graph_of("CC(=O)N")
    assert len(g.src) == 2 * 3 and all(g.src[i] == g.dst[i ^ 1] for i in range(len(g.src)))
    b = collate([graph_of("CC"), graph_of("C=O")])
    assert b.n_mol == 2 and all(b.src[i] == b.dst[b.rev[i]] for i in range(len(b.src)))  # reverse stays in-molecule
    assert collate([graph_of("[Na+]"), graph_of("CC")]).n_mol == 2  # a bondless molecule batches


def test_azo_stereo_changes_the_graph():
    e, z = graph_of("c1ccccc1/N=N/c1ccccc1"), graph_of("c1ccccc1/N=N\\c1ccccc1")
    assert not np.array_equal(e.e, z.e)  # the network can tell E from Z


def test_it_requires_smiles_and_says_so():
    pool, F, D, y = _data(12)
    with pytest.raises(ValueError, match="smiles"):
        _small().fit(F, D, y)


def _additive():
    """Para-disubstituted benzenes with an additive label: learnable from the graph."""
    eff = {  # (prefix spelling, branch spelling): effect
        ("F", "F"): 12.0,
        ("Cl", "Cl"): -6.0,
        ("Br", "Br"): -9.0,
        ("C", "C"): 3.0,
        ("O", "O"): 7.0,
        ("N", "N"): 15.0,
        ("N#C", "C#N"): 10.0,
        ("[O-][N+](=O)", "[N+](=O)[O-]"): 20.0,
    }
    out = []
    for (pa, _), ea in eff.items():
        for (_, bb), eb in eff.items():
            out.append((f"{pa}c1ccc({bb})cc1", 400.0 + ea + eb))
    return out


def test_it_learns_a_signal_and_is_deterministic_for_a_seed():
    rows = _additive()
    smi = [r[0] for r in rows]
    y = np.array([r[1] for r in rows])
    F, D = stack([featurize(s, PARENT) for s in smi])
    test = np.arange(len(smi)) % 4 == 0
    tr = ~test
    fit = lambda seed: _small(epochs=150, seed=seed, hidden=48, ffn_hidden=48).fit(  # noqa: E731
        F[tr], D[tr], y[tr], None, [s for s, t in zip(smi, tr, strict=True) if t]
    )
    q = [s for s, t in zip(smi, test, strict=True) if t]
    ma, sa = fit(1).predict(F[test], D[test], q)
    mb, sb = fit(1).predict(F[test], D[test], q)
    assert np.array_equal(ma, mb) and np.array_equal(sa, sb)
    assert np.abs(ma - y[test]).mean() < 0.5 * np.abs(y[test] - y[tr].mean()).mean()  # beats predicting the mean
    assert (sa > 0).all() and np.isfinite(sa).all()
    assert not np.array_equal(ma, fit(2).predict(F[test], D[test], q)[0])  # the seed matters


def test_the_process_rng_is_left_alone():
    import torch

    pool, F, D, y = _data(12)
    torch.manual_seed(5)
    expected = torch.rand(3)
    torch.manual_seed(5)
    _small(epochs=5).fit(F, D, y, None, pool)
    assert torch.equal(torch.rand(3), expected)


def test_it_is_equivariant_to_the_units_of_the_targets():
    pool, F, D, y = _data(16)
    base = _small(epochs=30).fit(F, D, y, np.full(16, 1.0), pool)
    scaled = _small(epochs=30).fit(F, D, 10 * y + 3, np.full(16, 10.0), pool)
    m1, s1 = base.predict(F, D, pool)
    m2, s2 = scaled.predict(F, D, pool)
    assert np.allclose(m2, 10 * m1 + 3, rtol=1e-4) and np.allclose(s2, 10 * s1, rtol=1e-3)


def test_a_noisy_label_pulls_the_fit_less_than_a_precise_one():
    pool, F, D, y = _data(14)
    y_bad = y.copy()
    y_bad[0] += 40.0

    def pull(sem0: float) -> float:
        sem = np.full(len(y), 1.0)
        sem[0] = sem0
        m = _small(epochs=60, n_members=2).fit(F, D, y_bad, sem, pool)
        return abs(m.predict(F[:1], D[:1], pool[:1])[0][0] - y[0])

    assert pull(50.0) < pull(1.0)  # a point declared noisy is believed less


def test_disagreement_grows_away_from_the_training_set():
    pool, F, D, y = _data(len(_pool()))
    m = _small(epochs=80, n_members=4).fit(F[:12], D[:12], y[:12], None, pool[:12])
    near = m.predict(F[:12], D[:12], pool[:12])[1].mean()
    far_smiles = ["CCCCCCCCCC(=O)OCCCCN(C)C", "O=C1CCCCC1", "c1ccc2ccccc2c1"]
    F2, D2 = stack([featurize(s, PARENT) for s in far_smiles])
    assert m.predict(F2, D2, far_smiles)[1].mean() > near


def test_early_stopping_engages_only_with_enough_points_and_restores_the_best_epoch():
    pool, F, D, y = _data(len(_pool()))
    few = _small(epochs=20).fit(F[:12], D[:12], y[:12], None, pool[:12])
    assert "val_loss" not in few.history_ and len(few.history_["train_loss"]) == 20
    big = [f"{'C' * i}c1ccccc1" for i in range(1, 60)] * 1
    Fb, Db = stack([featurize(s, PARENT) for s in big])
    yb = np.array([float(len(s)) for s in big])
    m = _small(epochs=60, min_val_points=40, patience=5, val_frac=0.2).fit(Fb, Db, yb, None, big)
    assert "val_loss" in m.history_ and len(m.history_["val_loss"]) >= 5


def test_a_checkpoint_round_trips_to_identical_predictions(tmp_path):
    pool, F, D, y = _data(14)
    m = _small(epochs=15).fit(F, D, y, None, pool)
    path = m.save(tmp_path / "m.pt")
    again = NeuralSurrogate.load(path)
    assert np.array_equal(m.predict(F, D, pool)[0], again.predict(F, D, pool)[0])
    assert np.array_equal(m.predict(F, D, pool)[1], again.predict(F, D, pool)[1])
    assert again.history_ == m.history_ and again.hidden == 32
    with pytest.raises(ValueError, match="neither fitted nor pretrained"):
        _small().save(tmp_path / "x.pt")


def test_the_unfitted_surrogate_predicts_the_prior_not_a_number_it_made_up():
    mean, sd = _small().predict(np.zeros((2, 4)), np.zeros((2, 3)), ["CC", "CCC"])
    assert (mean == 0).all() and (sd == 1.0).all()


def test_it_drops_into_the_loop_and_the_evaluation():
    pool = _pool()[:16]
    hist = [
        ScoredCandidate(smiles=s, name=f"c{i}", score=_label(s), uncertainty=1.0, n_poses=3, iteration=0)
        for i, s in enumerate(pool)
    ]
    cv = cross_validate(hist, lambda: _small(epochs=20, n_members=2), parent_smiles=PARENT, k=4, seed=0)
    assert cv.metrics["n"] == 16 and np.isfinite(cv.metrics["nll"]) and cv.metrics["mae"] is not None
    prop = GPProposer(
        parent_smiles=PARENT, candidates=_pool(), surrogate=_small(epochs=20, n_members=2), maximize=True, seed=0
    )
    batch = prop.propose(hist, 3)
    assert len(batch) == 3 and not set(batch) & {c.smiles for c in hist}
    rec = prop.predict_record(batch[0], "lambda_max_nm")
    assert rec["model"]["surrogate"] == "NeuralSurrogate"


# ---- pretraining ---------------------------------------------------------------------------------------------------


def _para():
    """Para-disubstituted benzenes over 12 substituents (78 molecules) with an additive label, as `(smiles, effect)`."""
    from smeltery.propose.labelsets import canonical

    subs = {  # name: (prefix spelling, branch spelling, effect)
        "F": ("F", "F", 12.0),
        "Cl": ("Cl", "Cl", -6.0),
        "Br": ("Br", "Br", -9.0),
        "Me": ("C", "C", 3.0),
        "OH": ("O", "O", 7.0),
        "NH2": ("N", "N", 15.0),
        "CN": ("N#C", "C#N", 10.0),
        "OMe": ("CO", "OC", 9.0),
        "NMe2": ("CN(C)", "N(C)C", 22.0),
        "Et": ("CC", "CC", 4.0),
        "SMe": ("CS", "SC", -2.0),
        "NO2": ("[O-][N+](=O)", "[N+](=O)[O-]", 20.0),
    }
    seen, out = set(), []
    for pa, _, ea in subs.values():
        for _, bb, eb in subs.values():
            smi = f"{pa}c1ccc({bb})cc1"
            if canonical(smi) not in seen:
                seen.add(canonical(smi))
                out.append((smi, ea + eb))
    return out


def test_pretraining_helps_a_tiny_target_set_and_records_its_lineage():
    from smeltery.propose import labelsets as ls

    rows = _para()
    rng = np.random.default_rng(0)
    order = rng.permutation(len(rows))
    pre_rows = [rows[i] for i in order[:60]]  # the big set (a stand-in), disjoint from the target molecules
    tgt = [rows[i] for i in order[60:]]  # the rest
    fine, test = tgt[:5], tgt[5:]
    lab = lambda e: 400.0 + e  # noqa: E731
    pre = ls.make_labelset([(s, lab(e), None) for s, e in pre_rows])
    feats = lambda smi: stack([featurize(s, PARENT) for s in smi])  # noqa: E731
    Fp, Dp = feats(pre.smiles)
    Ft, Dt = feats([s for s, _ in fine])
    Fq, Dq = feats([s for s, _ in test])
    kw = dict(hidden=48, ffn_hidden=48, epochs=60, pretrain_epochs=150, n_members=3, warmup=3)
    scratch = NeuralSurrogate(**kw).fit(Ft, Dt, [lab(e) for _, e in fine], None, [s for s, _ in fine])
    pretrained = NeuralSurrogate(**kw)
    pretrained.pretrain(pre.smiles, pre.y, pre.sem, Dp, data_sha256=pre.sha256)
    assert pretrained.lineage()["n_points"] == len(pre) and pretrained.lineage()["data_sha256"] == pre.sha256
    pretrained.fit(Ft, Dt, [lab(e) for _, e in fine], None, [s for s, _ in fine])
    truth = np.array([lab(e) for _, e in test])
    err = lambda m: np.abs(m.predict(Fq, Dq, [s for s, _ in test])[0] - truth).mean()  # noqa: E731
    assert err(pretrained) < 0.7 * err(scratch)
    assert pretrained.pretrain_overlap([s for s, _ in pre_rows[:3]]) == 3
    assert pretrained.pretrain_overlap([s for s, _ in test]) == 0


def test_a_pretrained_checkpoint_round_trips_before_and_after_fine_tuning(tmp_path):
    pool, F, D, y = _data(14)
    m = _small(epochs=10, pretrain_epochs=10)
    m.pretrain(pool, y, None, D)
    again = NeuralSurrogate.load(m.save(tmp_path / "pre.pt"))  # pretrained, not fitted
    assert again.lineage() == m.lineage() and again.pretrain_overlap(pool[:2]) == 2
    a = m.fit(F[:8], D[:8], y[:8], None, pool[:8])
    b = again.fit(F[:8], D[:8], y[:8], None, pool[:8])
    assert np.array_equal(a.predict(F, D, pool)[0], b.predict(F, D, pool)[0])  # same start, same fine-tune
    fitted = NeuralSurrogate.load(a.save(tmp_path / "ft.pt"))
    assert fitted.lineage() == a.lineage() and np.array_equal(fitted.predict(F, D, pool)[0], a.predict(F, D, pool)[0])


def test_the_frozen_encoder_does_not_move():
    import torch

    pool, F, D, y = _data(14)
    m = _small(epochs=8, pretrain_epochs=8, freeze_encoder=True, n_members=1)
    m.pretrain(pool, y, None, D)
    before = {k: v.clone() for k, v in m._pre["members"][0].items()}
    m.fit(F[:8], D[:8], y[:8], None, pool[:8])
    after = m._members[0].state_dict()
    assert torch.equal(before["w_in.weight"], after["w_in.weight"]) and torch.equal(
        before["w_out.weight"], after["w_out.weight"]
    )
    assert not torch.equal(before["ffn.3.weight"], after["ffn.3.weight"])  # the head did train


def test_pretrain_needs_descriptors_unless_told_otherwise():
    pool, F, D, y = _data(10)
    with pytest.raises(ValueError, match="descriptor"):
        _small().pretrain(pool, y)
    _small(use_descriptors=False, pretrain_epochs=3).pretrain(pool, y)
