"""The active-learning proposer: GP on fingerprints + relative descriptors, per-point noise, diverse EI batches.

No ferric and no QM here: the proposer is pure cheminformatics + numpy, driven by fabricated scores, so it runs in
the bench gate. ferric is exercised by the excited-state tier tests.
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from smeltery.al import ScoredCandidate
from smeltery.propose import (
    GaussianProcess,
    GPProposer,
    compare_surrogates,
    congeneric_pool,
    expected_improvement,
    select_batch,
    tanimoto,
    tanimoto_distance,
)
from smeltery.propose.features import featurize, stack

PARENT = "c1ccccc1C(=O)O"
SUBS = {"F": "F", "Cl": "Cl", "C": "C", "N": "N", "O": "O", "CN": "C#N"}


def _proposer(**kw):
    return GPProposer(parent_smiles=PARENT, substituents=SUBS, max_candidates=80, seed=1, **kw)


# ---- features and kernels --------------------------------------------------------------------------------------


def test_tanimoto_of_identical_fingerprints_is_one():
    f = featurize("c1ccccc1F", PARENT).fingerprint[None, :]
    assert tanimoto(f, f)[0, 0] == pytest.approx(1.0)
    assert tanimoto_distance(f, f)[0, 0] == pytest.approx(0.0)


def test_relative_descriptors_put_the_parent_at_the_origin():
    assert np.allclose(featurize(PARENT, PARENT).descriptors, 0.0)


def test_tanimoto_is_symmetric_and_in_unit_interval():
    feats = [featurize(s, PARENT).fingerprint for s in ("c1ccccc1F", "c1ccccc1Cl", "c1ccccc1C#N")]
    M = tanimoto(np.vstack(feats), np.vstack(feats))
    assert np.allclose(M, M.T)
    assert M.min() >= 0.0 and M.max() <= 1.0 + 1e-9


# ---- the Gaussian process --------------------------------------------------------------------------------------


def test_gp_interpolates_training_points_at_the_noise_floor():
    """With near-zero noise the posterior mean hits the training targets and the sd collapses there."""
    smis = ["c1ccccc1F", "c1ccccc1Cl", "c1ccccc1C#N", "c1ccccc1C"]
    F, D = stack([featurize(s, PARENT) for s in smis])
    y = np.array([1.0, 2.0, -1.0, 0.5])
    gp = GaussianProcess(noise_floor=1e-4).fit(F, D, y, sem=np.full(len(y), 1e-4))
    mean, sd = gp.predict(F, D)
    assert np.allclose(mean, y, atol=1e-2)
    assert np.all(sd < 0.05)


def test_gp_per_point_noise_follows_the_sems():
    """A point given a large SEM is fit loosely; a small-SEM point is fit tightly. That is the whole reason the
    records carry a SEM, so the GP must honour it."""
    smis = ["c1ccccc1F", "c1ccccc1Cl"]
    F, D = stack([featurize(s, PARENT) for s in smis])
    y = np.array([5.0, -5.0])
    loose = GaussianProcess(noise_floor=1e-6).fit(F, D, y, sem=np.array([3.0, 1e-6]))
    m_loose, _ = loose.predict(F, D)
    tight = GaussianProcess(noise_floor=1e-6).fit(F, D, y, sem=np.array([1e-6, 1e-6]))
    m_tight, _ = tight.predict(F, D)
    # the high-SEM point (index 0) is pulled further from its target when noisy than when precise
    assert abs(m_loose[0] - y[0]) > abs(m_tight[0] - y[0])


def test_gp_falls_back_to_the_floor_for_a_missing_or_nonfinite_sem():
    smis = ["c1ccccc1F", "c1ccccc1Cl"]
    F, D = stack([featurize(s, PARENT) for s in smis])
    y = np.array([1.0, -1.0])
    # NaN SEM (a single-conformer label) must not blow up the Cholesky
    gp = GaussianProcess(noise_floor=0.5).fit(F, D, y, sem=np.array([math.nan, 0.1]))
    mean, sd = gp.predict(F, D)
    assert np.all(np.isfinite(mean)) and np.all(np.isfinite(sd))


def test_gp_prior_before_fit():
    gp = GaussianProcess()
    F, D = stack([featurize("c1ccccc1F", PARENT)])
    mean, sd = gp.predict(F, D)
    assert mean[0] == 0.0 and sd[0] == pytest.approx(gp.kernel.sigma_f)


# ---- expected improvement + diversity --------------------------------------------------------------------------


def test_expected_improvement_is_higher_for_a_lower_predicted_minimiser():
    mean = np.array([0.0, 2.0])
    sd = np.array([1.0, 1.0])
    ei = expected_improvement(mean, sd, y_best=1.0)
    assert ei[0] > ei[1]  # the point predicted below the incumbent is the better buy


def test_expected_improvement_is_nonnegative_and_zero_without_uncertainty_above_incumbent():
    ei = expected_improvement(np.array([5.0]), np.array([0.0]), y_best=1.0)
    assert ei[0] == 0.0  # a certain point worse than the incumbent cannot improve


def test_select_batch_spreads_over_fingerprint_space():
    """Two near-duplicates and one distant candidate, all equal EI: the batch of two takes the distant one, not the
    second near-duplicate."""
    smis = ["c1ccccc1F", "c1ccccc1Cl", "c1ccc(C#N)cc1C#N"]
    F, _ = stack([featurize(s, PARENT) for s in smis])
    ei = np.ones(3)
    batch = select_batch(ei, F, k=2, gamma=2.0)
    assert len(batch) == 2
    assert 2 in batch  # the distant candidate is always picked for diversity


def test_select_batch_is_deterministic_and_bounded_by_pool():
    F, _ = stack([featurize(s, PARENT) for s in ("c1ccccc1F", "c1ccccc1Cl")])
    ei = np.array([0.3, 0.3])
    assert select_batch(ei, F, k=5) == select_batch(ei, F, k=5)
    assert len(select_batch(ei, F, k=5)) == 2


# ---- the congeneric pool ---------------------------------------------------------------------------------------


def test_congeneric_pool_keeps_the_parent_first_and_dedups():
    rep = congeneric_pool(PARENT, ["c1ccccc1F", "c1ccccc1F", PARENT])
    assert rep.pool[0] != "" and len(rep.pool) == 2  # parent + one unique analogue
    from rdkit import Chem

    assert rep.pool[0] == Chem.MolToSmiles(Chem.MolFromSmiles(PARENT))


def test_congeneric_pool_drops_an_off_scaffold_molecule_and_says_why():
    rep = congeneric_pool(PARENT, ["CCO"], min_core_fraction=0.6)
    assert "CCO" not in rep.pool
    assert any("CCO" in d or "MCS" in d for d in rep.dropped)


def test_congeneric_pool_reports_an_unparseable_candidate():
    rep = congeneric_pool(PARENT, ["not-a-smiles"])
    assert any("unparseable" in d for d in rep.dropped)


# ---- the proposer end to end -----------------------------------------------------------------------------------


def test_proposer_enumerates_a_congeneric_pool():
    p = _proposer()
    pool = p._ensure_pool()
    assert len(pool) >= 3
    assert p.pool_report.pool == pool


def test_proposer_cold_start_explores_without_the_parent():
    from smeltery.propose.congeneric import _canonical

    p = _proposer()
    batch = p.propose([], 4)
    assert 2 <= len(batch) <= 4
    assert _canonical(PARENT) not in batch
    assert len(set(batch)) == len(batch)  # no duplicates


def test_proposer_prefers_the_predicted_minimisers_once_fit():
    """Fabricate a strong signal -- fluorinated analogues score low (good) -- and check the warm batch is drawn
    toward fluorinated candidates rather than chosen at random."""
    p = _proposer(diversity_gamma=0.3)
    cold = p.propose([], 6)
    history = [
        ScoredCandidate(
            smiles=s,
            name=f"c{i}",
            score=-3.0 if "F" in s else 2.0,
            uncertainty=0.2,
            n_poses=3,
            iteration=0,
        )
        for i, s in enumerate(cold)
    ]
    p.fit(history)
    warm = p.propose(history, 3)
    assert warm and all(s not in {c.smiles for c in history} for s in warm)
    # the GP learned F is good; at least one proposal should carry an F (there are F-analogues left in the pool)
    f_left = [s for s in p._ensure_pool() if "F" in s and s not in {c.smiles for c in history}]
    if f_left:
        assert any("F" in s for s in warm)


def test_proposer_exposes_a_prediction_for_the_record():
    p = _proposer()
    cold = p.propose([], 4)
    history = [
        ScoredCandidate(smiles=s, name=f"c{i}", score=float(i), uncertainty=0.3, n_poses=3, iteration=0)
        for i, s in enumerate(cold)
    ]
    p.fit(history)
    pred = p.predict_record(cold[0], "lambda_max_nm")
    assert pred["quantity"] == "lambda_max_nm"
    assert math.isfinite(pred["mean"]) and math.isfinite(pred["std"])
    assert pred["model"]["kind"] == "gp"


def test_proposer_maximize_flips_the_objective():
    """With maximize=True the proposer should chase HIGH scores. Fit on a signal where chlorine is high-scoring and
    check the warm batch leans chlorine."""
    p = _proposer(maximize=True, diversity_gamma=0.2)
    cold = p.propose([], 6)
    history = [
        ScoredCandidate(
            smiles=s, name=f"c{i}", score=9.0 if "Cl" in s else 0.0, uncertainty=0.2, n_poses=3, iteration=0
        )
        for i, s in enumerate(cold)
    ]
    p.fit(history)
    # the predicted mean for a Cl analogue should exceed that for a plain-C analogue
    cl = [s for s in p._ensure_pool() if "Cl" in s and s not in {c.smiles for c in history}]
    c = [s for s in p._ensure_pool() if "Cl" not in s and s not in {c.smiles for c in history}]
    if cl and c:
        assert p.predict_record(cl[0], "q")["mean"] > p.predict_record(c[0], "q")["mean"]


def test_proposer_is_swappable_and_surrogates_compare():
    """The surrogate is injected and compare_surrogates scores two on the same history -- the GNN-swap boundary."""
    p = _proposer(surrogate=GaussianProcess(noise_floor=0.3))
    assert isinstance(p._new_surrogate(), GaussianProcess)
    cold = p.propose([], 5)
    history = [
        ScoredCandidate(smiles=s, name=f"c{i}", score=float(i) - 2, uncertainty=0.3, n_poses=3, iteration=0)
        for i, s in enumerate(cold)
    ]
    out = compare_surrogates(
        history, {"gp": GaussianProcess(), "gp-smooth": GaussianProcess(noise_floor=1.0)}, parent_smiles=PARENT
    )
    assert set(out) == {"gp", "gp-smooth"}
    assert out["gp"]["n"] == len(history) and out["gp"]["mae"] is not None


def test_the_pool_excludes_stereoisomers_of_the_parent_by_default():
    """E/Z of an azo parent is a photoswitch question, not a congeneric analogue: off unless asked."""
    parent = "CN(C)c1ccc(/N=N/c2ccc([N+](=O)[O-])cc2)cc1"
    p = GPProposer(parent_smiles=parent, substituents={"F": "F", "Cl": "Cl"}, max_candidates=80, seed=0)
    pool = p._ensure_pool()
    assert not [s for s in pool if "/N=N\\" in s]  # no Z isomer of the chromophore
    assert all("/N=N/" in s for s in pool)  # every analogue inherits the parent's explicit E
