"""ML-ops around the surrogate: the SMILES-aware protocol, evaluation with calibration, simulated active-learning
replay, and content-addressed evaluation records. Pure numpy + RDKit; no QM."""

from __future__ import annotations

import json

import numpy as np
import pytest

from smeltery.al import PoolProposer, ScoredCandidate
from smeltery.propose import GaussianProcess, GPProposer, compare_surrogates
from smeltery.propose import runrecord as rr
from smeltery.propose.base import accepts_smiles
from smeltery.propose.evaluate import compare_replays, cross_validate, predictive_metrics, replay
from smeltery.propose.features import featurize, stack

PARENT = "c1ccccc1C(=O)O"
SUBS = {"F": "F", "Cl": "Cl", "C": "C", "N": "N", "O": "O", "CN": "C#N"}


def _pool():
    p = GPProposer(parent_smiles=PARENT, substituents=SUBS, max_candidates=80)
    return [s for s in p._ensure_pool() if s != p._ensure_pool()[0]]


def _label(smi: str) -> float:
    return 100.0 + 20.0 * ("F" in smi) + 8.0 * ("C#N" in smi) - 5.0 * ("Cl" in smi) + 0.3 * len(smi)


def _history(n=None):
    pool = _pool()[:n]
    return [
        ScoredCandidate(smiles=s, name=f"c{i}", score=_label(s), uncertainty=1.0, n_poses=3, iteration=0)
        for i, s in enumerate(pool)
    ]


# ---- the SMILES-aware protocol ---------------------------------------------------------------------------------


class _Recording:
    """A surrogate that wants the molecules: it records the SMILES it was handed."""

    def __init__(self):
        self.fit_smiles = self.predict_smiles = None

    def fit(self, F, D, y, sem=None, smiles=None):
        self.fit_smiles = list(smiles)
        self.mean = float(np.mean(y))
        return self

    def predict(self, F, D, smiles=None):
        self.predict_smiles = list(smiles)
        return np.full(len(F), self.mean), np.ones(len(F))


class _Legacy:
    """A surrogate written before `smiles` existed: arrays only."""

    def fit(self, F, D, y, sem=None):
        self.mean = float(np.mean(y))
        return self

    def predict(self, F, D):
        return np.full(len(F), self.mean), np.ones(len(F))


def test_accepts_smiles_detects_the_keyword():
    assert accepts_smiles(_Recording().fit) and accepts_smiles(GaussianProcess().fit)
    assert not accepts_smiles(_Legacy().fit)
    assert accepts_smiles(lambda *a, **kw: None)


def test_the_proposer_hands_a_smiles_aware_surrogate_its_molecules_in_row_order():
    rec = _Recording()
    p = GPProposer(parent_smiles=PARENT, substituents=SUBS, max_candidates=80, surrogate=rec)
    hist = _history(6)
    p.fit(hist)
    assert rec.fit_smiles == [c.smiles for c in hist]
    batch = p.propose(hist, 3)
    assert batch and rec.predict_smiles is not None
    assert all(s in p._ensure_pool() for s in rec.predict_smiles)  # it was asked about pool molecules


def test_a_legacy_surrogate_without_smiles_still_works_everywhere():
    p = GPProposer(parent_smiles=PARENT, substituents=SUBS, max_candidates=80, surrogate=_Legacy())
    hist = _history(6)
    p.fit(hist)
    assert p.propose(hist, 3)
    assert p.predict_record(_pool()[0], "q")["model"]["kind"] == "gp"
    out = compare_surrogates(hist, {"legacy": _Legacy()}, parent_smiles=PARENT)
    assert out["legacy"]["n"] == len(hist)


def test_cross_validate_gives_the_surrogate_its_training_molecules_only():
    seen = []

    class Spy(_Recording):
        def fit(self, F, D, y, sem=None, smiles=None):
            seen.append(list(smiles))
            return super().fit(F, D, y, sem, smiles)

    hist = _history(10)
    cross_validate(hist, Spy, parent_smiles=PARENT, k=5, seed=1)
    assert len(seen) == 5 and all(len(s) == 8 for s in seen)  # 10 points, 5 folds: 8 train each


# ---- the GP's scale ----------------------------------------------------------------------------------------------


def _fit_predict(gp, hist, scale=1.0, shift=0.0):
    F, D = stack([featurize(c.smiles, PARENT) for c in hist])
    y = np.array([c.score for c in hist]) * scale + shift
    return gp.fit(F, D, y, np.full(len(y), 1.0 * scale)).predict(F, D)


def test_the_gp_is_equivariant_to_the_units_of_the_targets():
    """The regression this guards: a fixed unit kernel amplitude could not express a label spread of tens, so on nm the
    GP collapsed to the mean. Rescaling and shifting y (and its noise) must rescale and shift the prediction, not change
    its quality."""
    hist = _history(12)
    m1, s1 = _fit_predict(GaussianProcess(noise_floor=0.5), hist)
    m2, s2 = _fit_predict(GaussianProcess(noise_floor=0.5 * 40.0), hist, scale=40.0, shift=1000.0)
    assert np.allclose(m2, m1 * 40.0 + 1000.0, rtol=1e-6, atol=1e-6)
    assert np.allclose(s2, s1 * 40.0, rtol=1e-6, atol=1e-6)


def test_the_gp_learns_a_signal_whose_spread_is_tens_of_units():
    hist = _history(14)
    res = cross_validate(hist, lambda: GaussianProcess(noise_floor=1.0), parent_smiles=PARENT, k=7, seed=0)
    assert res.metrics["spearman"] is not None and res.metrics["spearman"] > 0.5


def test_optimised_hyperparameters_are_recorded_on_the_fitted_model_not_the_config():
    gp = GaussianProcess()
    _fit_predict(gp, _history(10))
    assert gp.kernel_ is not None and gp.kernel_.sigma_f in gp.sigma_grid and gp.kernel_.length in gp.length_grid
    assert gp.kernel.sigma_f == 1.0  # the starting point is untouched


# ---- predictive metrics ------------------------------------------------------------------------------------------


def test_a_calibrated_predictor_scores_near_the_nominal_coverage_and_unit_z():
    rng = np.random.default_rng(0)
    n = 20000
    mean = rng.normal(0, 5, n)
    sd = np.full(n, 2.0)
    y = mean + rng.normal(0, 2.0, n)
    m = predictive_metrics(y, mean, sd)
    assert m["coverage_68"] == pytest.approx(0.683, abs=0.02)
    assert m["coverage_95"] == pytest.approx(0.95, abs=0.01)
    assert m["z_rms"] == pytest.approx(1.0, abs=0.03)


def test_an_overconfident_predictor_is_caught_by_calibration_though_its_error_is_the_same():
    rng = np.random.default_rng(1)
    n = 5000
    mean = rng.normal(0, 5, n)
    y = mean + rng.normal(0, 2.0, n)
    honest = predictive_metrics(y, mean, np.full(n, 2.0))
    cocky = predictive_metrics(y, mean, np.full(n, 0.5))
    assert honest["mae"] == cocky["mae"] and honest["rmse"] == cocky["rmse"]  # error cannot tell them apart
    assert cocky["nll"] > honest["nll"] + 1.0
    assert cocky["coverage_95"] < 0.5 and cocky["z_rms"] > 3.0


def test_label_noise_is_added_to_the_predicted_variance_and_can_be_switched_off():
    y, mean, sd, sem = [0.0, 0.0], [3.0, 3.0], [1.0, 1.0], [4.0, 4.0]
    with_noise = predictive_metrics(y, mean, sd, sem)
    without = predictive_metrics(y, mean, sd, sem, include_label_noise=False)
    assert with_noise["z_rms"] == pytest.approx(3.0 / np.sqrt(1 + 16))
    assert without["z_rms"] == pytest.approx(3.0)


def test_nonfinite_points_are_dropped_and_counted_and_an_empty_set_is_all_none():
    m = predictive_metrics([1.0, np.nan, 3.0], [1.0, 2.0, 3.0], [1.0, 1.0, 1.0])
    assert m["n"] == 2 and m["n_dropped"] == 1
    e = predictive_metrics([], [], [])
    assert e["n"] == 0 and e["mae"] is None and e["nll"] is None


def test_spearman_is_none_for_a_constant_series_and_one_for_a_monotone_one():
    assert predictive_metrics([1, 2, 3, 4], [1, 2, 3, 4], [1] * 4)["spearman"] == pytest.approx(1.0)
    assert predictive_metrics([1, 2, 3, 4], [5, 5, 5, 5], [1] * 4)["spearman"] is None


# ---- cross-validation --------------------------------------------------------------------------------------------


def test_every_point_is_in_exactly_one_test_fold_and_the_split_is_deterministic():
    hist = _history(13)
    a = cross_validate(hist, GaussianProcess, parent_smiles=PARENT, k=4, seed=3)
    b = cross_validate(hist, GaussianProcess, parent_smiles=PARENT, k=4, seed=3)
    c = cross_validate(hist, GaussianProcess, parent_smiles=PARENT, k=4, seed=4)
    assert sorted(set(a.folds)) == [0, 1, 2, 3] and len(a.folds) == 13
    assert np.isfinite(a.mean).all() and np.isfinite(a.sd).all()  # every point got an out-of-fold prediction
    assert a.folds == b.folds and np.array_equal(a.mean, b.mean)
    assert a.folds != c.folds


def test_k_none_is_leave_one_out_and_too_few_points_is_refused():
    hist = _history(6)
    assert len(set(cross_validate(hist, GaussianProcess, parent_smiles=PARENT, k=None).folds)) == 6
    with pytest.raises(ValueError, match="at least 3"):
        cross_validate(hist[:2], GaussianProcess, parent_smiles=PARENT)


def test_maximize_is_the_exact_mirror_and_reports_in_the_objectives_own_sense():
    """A GP is symmetric under negating its targets, so the out-of-fold predictions must be identical whichever way the
    objective points, and `y` must be the label as given (not negated). A sign slip in the maximize path would break
    both. (Predictive quality is not asserted at ten points: a GP on so few can be anti-correlated by chance.)"""
    hist = _history(14)
    kw = dict(parent_smiles=PARENT, k=7, seed=0)
    lo = cross_validate(hist, lambda: GaussianProcess(noise_floor=1.0), maximize=False, **kw)
    hi = cross_validate(hist, lambda: GaussianProcess(noise_floor=1.0), maximize=True, **kw)
    assert np.allclose(hi.y, [c.score for c in hist])
    assert np.allclose(hi.mean, lo.mean) and np.allclose(hi.sd, lo.sd)


# ---- replay ------------------------------------------------------------------------------------------------------


def _labels():
    return {s: (_label(s), 1.0) for s in _pool()}


class _Oracle:
    """Proposes labelled molecules best-first: the upper bound a replay can show."""

    def __init__(self, labels, maximize):
        self.order = sorted(labels, key=lambda s: labels[s][0], reverse=maximize)

    def propose(self, history, n):
        seen = {c.smiles for c in history}
        return [s for s in self.order if s not in seen][:n]


def test_a_best_first_oracle_finds_the_best_on_its_first_iteration():
    labels = _labels()
    init = sorted(labels)[:2]
    res = replay(labels, lambda: _Oracle(labels, True), initial=init, iterations=3, batch=2, maximize=True)
    assert res.iterations_to_best == 1 and res.regret_curve[1] == 0.0
    assert res.stopped == "iterations"


def test_the_best_curve_never_gets_worse_and_evaluations_count_every_label_bought():
    labels = _labels()
    res = replay(labels, lambda: PoolProposer(list(labels), seed=0), initial=sorted(labels)[:3], iterations=4, batch=2)
    assert all(
        b >= a for a, b in zip(res.best_curve[1:], res.best_curve[:-1], strict=False)
    )  # minimise: non-increasing
    assert res.evaluations == [3, 5, 7, 9, 11]
    assert res.regret_curve[-1] == pytest.approx(res.best_curve[-1] - min(v for v, _ in labels.values()))


def test_a_proposal_with_no_label_is_dropped_not_invented_and_an_empty_batch_stops_the_replay():
    labels = _labels()

    class Stranger:
        def propose(self, history, n):
            return ["CCO"]  # a molecule the labelled set knows nothing about

    res = replay(labels, Stranger, initial=sorted(labels)[:2], iterations=3, batch=2)
    assert res.stopped == "exhausted" and res.picks == [] and res.evaluations == [2]


def test_replay_refuses_an_initial_molecule_without_a_label_and_an_empty_set():
    with pytest.raises(ValueError, match="no label"):
        replay(_labels(), lambda: PoolProposer(["CCO"]), initial=["CCO"], iterations=1, batch=1)
    with pytest.raises(ValueError, match="labelled set"):
        replay({}, lambda: PoolProposer([]), initial=[], iterations=1, batch=1)


def test_compare_replays_gives_every_proposer_the_same_initial_batch_per_seed_and_is_reproducible():
    labels = _labels()
    facs = {
        "gp": lambda seed: GPProposer(parent_smiles=PARENT, candidates=list(labels), maximize=True, seed=seed),
        "random": lambda seed: PoolProposer(list(labels), seed=seed),
    }
    kw = dict(seeds=[0, 1], n_initial=3, iterations=2, batch=2, maximize=True)
    a = compare_replays(labels, facs, **kw)
    b = compare_replays(labels, facs, **kw)
    for i in range(2):
        assert a["runs"]["gp"][i].initial == a["runs"]["random"][i].initial  # paired
    assert a["runs"]["gp"][0].initial != a["runs"]["gp"][1].initial  # but different seeds differ
    assert a["summary"] == b["summary"]
    assert len(a["summary"]["gp"]["mean_regret_curve"]) == 3  # initial + 2 iterations
    with pytest.raises(ValueError, match="leave something"):
        compare_replays(labels, facs, seeds=[0], n_initial=len(labels), iterations=1, batch=1)


def test_the_gp_proposer_only_proposes_from_a_candidates_override():
    labels = _labels()
    subset = sorted(labels)[:8]
    p = GPProposer(parent_smiles=PARENT, candidates=subset)
    assert set(p.propose([], 8)) <= set(subset)


# ---- run records -------------------------------------------------------------------------------------------------


def test_data_digest_ignores_order_and_changes_with_any_value():
    h = _history(6)
    assert rr.data_digest(h) == rr.data_digest(list(reversed(h)))
    bumped = [ScoredCandidate(**{**h[0].__dict__, "score": h[0].score + 0.001}), *h[1:]]
    assert rr.data_digest(bumped) != rr.data_digest(h)
    unscored = [*h, ScoredCandidate(smiles="CCO", name="x", score=None, uncertainty=None, n_poses=None, iteration=0)]
    assert rr.data_digest(unscored) == rr.data_digest(h)  # an unscored row is not data


def test_config_excludes_fitted_state_and_summarises_a_long_candidate_list():
    gp = GaussianProcess()
    _fit_predict(gp, _history(8))
    cfg = rr.config_of(gp)
    assert set(cfg) == {"kernel", "noise_floor", "optimize", "sigma_grid", "length_grid"}  # no arrays, no kernel_
    json.dumps(cfg)
    long = [f"C{'C' * i}" for i in range(50)]
    pcfg = rr.config_of(GPProposer(parent_smiles=PARENT, candidates=long))
    assert pcfg["candidates"]["n_items"] == 50 and len(pcfg["candidates"]["sha256"]) == 64


def _rec(**metrics):
    return rr.make_record(
        "cv",
        subject={"class": "X"},
        data={"data_sha256": "d" * 64, "n_points": 3},
        parameters={"k": 3},
        seeds={"folds": 0},
        metrics=metrics or {"nll": 1.0},
        env={"python": "x"},
    )


def test_a_record_is_a_content_address_with_no_clock_in_it():
    a, b = _rec(), _rec()
    assert a == b and rr.verify(a) and len(a["record_id"]) == 64
    assert _rec(nll=2.0)["record_id"] != a["record_id"]
    assert "created" not in json.dumps(a) and "host" not in json.dumps(a)


def test_nan_in_a_record_is_stored_as_null_never_as_a_string():
    r = _rec(nll=float("nan"), spearman=float("inf"))
    assert r["metrics"] == {"nll": None, "spearman": None}
    json.dumps(r, allow_nan=False)


def test_writing_is_idempotent_and_a_tampered_file_is_refused_on_read(tmp_path):
    r = _rec()
    p1 = rr.write_record(tmp_path, r)
    p2 = rr.write_record(tmp_path, r)
    assert p1 == p2 and len(list(tmp_path.glob("*.json"))) == 1
    assert rr.read_records(tmp_path) == [r]
    doc = json.loads(p1.read_text())
    doc["metrics"]["nll"] = 0.0001  # a flattering edit
    p1.write_text(json.dumps(doc))
    with pytest.raises(rr.RunRecordError, match="edited"):
        rr.read_records(tmp_path)


def test_an_unverifiable_record_is_not_written_and_other_json_is_skipped(tmp_path):
    bad = {**_rec(), "metrics": {"nll": 9.0}}
    with pytest.raises(rr.RunRecordError, match="does not verify"):
        rr.write_record(tmp_path, bad)
    (tmp_path / "notes.json").write_text('{"hello": 1}')
    (tmp_path / "junk.json").write_text("not json")
    assert rr.read_records(tmp_path) == []


def test_leaderboard_ranks_lists_missing_last_and_grouping_separates_datasets():
    mk = lambda nll, digest="a" * 64: rr.make_record(  # noqa: E731
        "cv",
        subject={"class": f"m{nll}"},
        data={"data_sha256": digest},
        parameters={},
        seeds={},
        metrics={"nll": nll} if nll is not None else {},
        env={},
    )
    recs = [mk(3.0), mk(1.0), mk(None), mk(2.0, "b" * 64)]
    board = rr.leaderboard(recs, "metrics.nll")
    assert [r["metrics"].get("nll") for r in board] == [1.0, 2.0, 3.0, None]
    assert [r["metrics"].get("nll") for r in rr.leaderboard(recs, "metrics.nll", lower_is_better=False)][:3] == [
        3.0,
        2.0,
        1.0,
    ]
    groups = rr.group_by_data(recs)
    assert {len(v) for v in groups.values()} == {3, 1}


def test_record_cv_end_to_end_is_reproducible_and_tied_to_the_data(tmp_path):
    hist = _history(12)
    r1, path = rr.record_cv(tmp_path, hist, lambda: GaussianProcess(noise_floor=1.0), parent_smiles=PARENT, k=4, seed=2)
    r2, path2 = rr.record_cv(
        tmp_path, hist, lambda: GaussianProcess(noise_floor=1.0), parent_smiles=PARENT, k=4, seed=2
    )
    assert r1["record_id"] == r2["record_id"] and path == path2  # same evaluation, same bytes
    assert r1["data"]["data_sha256"] == rr.data_digest(hist) and r1["data"]["n_points"] == 12
    assert r1["subject"]["class"] == "GaussianProcess" and r1["subject"]["source_sha256"]
    assert r1["seeds"] == {"folds": 2} and set(r1["metrics"]) >= {"nll", "coverage_95", "z_rms", "mae"}
    other, _ = rr.record_cv(tmp_path, hist, lambda: GaussianProcess(noise_floor=2.0), parent_smiles=PARENT, k=4, seed=2)
    assert other["record_id"] != r1["record_id"]  # a different config is a different record
    assert other["data"]["data_sha256"] == r1["data"]["data_sha256"]  # on the same data, so comparable
    assert len(rr.group_by_data(rr.read_records(tmp_path))) == 1


def test_record_replay_writes_one_record_per_proposer_on_shared_data(tmp_path):
    labels = _labels()
    facs = {
        "gp": lambda seed: GPProposer(parent_smiles=PARENT, candidates=list(labels), maximize=True, seed=seed),
        "random": lambda seed: PoolProposer(list(labels), seed=seed),
    }
    recs, paths = rr.record_replay(
        tmp_path, labels, facs, parent_smiles=PARENT, seeds=[0, 1], n_initial=3, iterations=2, batch=2, maximize=True
    )
    assert len(recs) == len(paths) == 2 and {r["subject"]["ref"] for r in recs} == {"gp", "random"}
    assert recs[0]["data"]["data_sha256"] == recs[1]["data"]["data_sha256"]
    assert len(rr.group_by_data(rr.read_records(tmp_path, kind="replay"))) == 1
    best = rr.leaderboard(recs, "metrics.final_mean_regret", kind="replay")
    assert best[0]["metrics"]["final_mean_regret"] <= best[-1]["metrics"]["final_mean_regret"]
