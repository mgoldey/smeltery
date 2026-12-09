"""Evaluating a surrogate or a proposer honestly: predictive metrics WITH calibration, cross-validation, and a
simulated active-learning replay.

Why calibration is here: the loop's acquisition (expected improvement) is driven by the surrogate's predicted `sd`. A
model with a low error and an `sd` that is too small stops exploring; one with an `sd` that is too large explores
forever. Error alone (MAE, RMSE) cannot tell them apart, so every metric set here also reports the Gaussian negative
log-likelihood, the interval coverage and the RMS z-score.

Why replay is here: the loop is judged on how fast it finds a good molecule, not on how well it predicts a held-out
point. `replay` runs the real proposer on a RETROSPECTIVE labelled set (labels the loop is allowed to "buy" one batch
at a time), from a fixed initial batch, and reports the best value found after each iteration. Two proposers given the
same seed see the same initial batch, so the comparison is paired.

Label noise: a label `y` carries its own SEM, and a surrogate's `sd` is the uncertainty of the underlying FUNCTION. To
compare the two fairly the label variance is added to the predicted variance before scoring
(`include_label_noise=True`, the default), the same way the GP adds it when fitting.
"""

from __future__ import annotations

import math
import random
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

import numpy as np

from ..al import Proposer, ScoredCandidate
from .base import Surrogate, call_fit, call_predict
from .features import DEFAULT_N_BITS, DEFAULT_RADIUS, featurize, stack

#: Floor on a predicted sd inside the likelihood: a surrogate claiming certainty is penalised, not divided by zero.
SD_FLOOR = 1e-9


# ---- predictive metrics -----------------------------------------------------------------------------------------


def _spearman(a: np.ndarray, b: np.ndarray) -> float | None:
    if len(a) < 3:
        return None

    def ranks(x: np.ndarray) -> np.ndarray:
        order = np.argsort(x, kind="stable")
        r = np.empty(len(x))
        i = 0
        while i < len(x):
            j = i
            while j + 1 < len(x) and x[order[j + 1]] == x[order[i]]:
                j += 1
            r[order[i : j + 1]] = (i + j) / 2.0
            i = j + 1
        return r

    ra, rb = ranks(np.asarray(a)), ranks(np.asarray(b))
    ra, rb = ra - ra.mean(), rb - rb.mean()
    denom = math.sqrt(float((ra**2).sum() * (rb**2).sum()))
    return None if denom == 0 else float((ra * rb).sum() / denom)


def predictive_metrics(
    y: Sequence[float],
    mean: Sequence[float],
    sd: Sequence[float],
    label_sem: Sequence[float] | None = None,
    *,
    include_label_noise: bool = True,
) -> dict:
    """Error and calibration of predictions `(mean, sd)` against observed `y`.

    * `mae`, `rmse`, `spearman` (rank agreement; None below three points or with a constant series).
    * `nll`: mean Gaussian negative log-likelihood of `y` under `N(mean, sd_total^2)`. Lower is better and, unlike the
      error, it punishes a wrong `sd` in either direction.
    * `coverage_68`, `coverage_95`: the fraction of points inside ±1 and ±1.96 `sd_total`. A calibrated model gives
      about 0.68 and 0.95; much lower means over-confident, much higher means under-confident.
    * `z_rms`: root-mean-square of `(y - mean) / sd_total`; about 1 when calibrated, above 1 over-confident.

    `sd_total = sqrt(sd^2 + label_sem^2)` when `label_sem` is given and `include_label_noise` (a missing or non-finite
    SEM contributes 0), else `sd`. Points with a non-finite `y` or `mean` are dropped and counted in `n_dropped`."""
    y = np.asarray(y, dtype=float)
    mean = np.asarray(mean, dtype=float)
    sd = np.asarray(sd, dtype=float)
    keep = np.isfinite(y) & np.isfinite(mean) & np.isfinite(sd)
    n_dropped = int((~keep).sum())
    y, mean, sd = y[keep], mean[keep], sd[keep]
    var = sd**2
    if include_label_noise and label_sem is not None:
        sem = np.asarray(label_sem, dtype=float)[keep]
        var = var + np.where(np.isfinite(sem), sem, 0.0) ** 2
    sd_total = np.sqrt(np.maximum(var, SD_FLOOR**2))
    n = len(y)
    if n == 0:
        return {
            "n": 0,
            "n_dropped": n_dropped,
            "mae": None,
            "rmse": None,
            "spearman": None,
            "nll": None,
            "coverage_68": None,
            "coverage_95": None,
            "z_rms": None,
        }
    err = y - mean
    z = err / sd_total
    nll = 0.5 * np.log(2 * math.pi * sd_total**2) + 0.5 * z**2
    return {
        "n": n,
        "n_dropped": n_dropped,
        "mae": float(np.abs(err).mean()),
        "rmse": float(np.sqrt((err**2).mean())),
        "spearman": _spearman(mean, y),
        "nll": float(nll.mean()),
        "coverage_68": float((np.abs(z) <= 1.0).mean()),
        "coverage_95": float((np.abs(z) <= 1.96).mean()),
        "z_rms": float(np.sqrt((z**2).mean())),
    }


# ---- cross-validation --------------------------------------------------------------------------------------------


@dataclass
class CVResult:
    """Out-of-fold predictions and their metrics. Arrays are in the order of the input history's scored points."""

    smiles: list[str]
    y: np.ndarray
    mean: np.ndarray
    sd: np.ndarray
    folds: list[int]
    metrics: dict = field(default_factory=dict)


def cross_validate(
    history: Sequence[ScoredCandidate],
    make_surrogate: Callable[[], Surrogate],
    *,
    parent_smiles: str,
    k: int | None = 5,
    seed: int = 0,
    maximize: bool = False,
    include_label_noise: bool = True,
    radius: int = DEFAULT_RADIUS,
    n_bits: int = DEFAULT_N_BITS,
    solvent: str | None = None,
) -> CVResult:
    """K-fold out-of-fold predictions of a surrogate on a scored history, with a fresh surrogate per fold
    (`make_surrogate`), folds assigned by a seeded shuffle. `k=None` (or `k >= n`) is leave-one-out. Targets are
    negated for `maximize` exactly as `GPProposer` does, and reported back in the objective's own sense."""
    pts = [c for c in history if c.score is not None and math.isfinite(c.score)]
    n = len(pts)
    if n < 3:
        raise ValueError(f"cross-validation needs at least 3 scored points, got {n}")
    k = n if k is None or k >= n else int(k)
    if k < 2:
        raise ValueError("k must be at least 2")
    sign = -1.0 if maximize else 1.0
    F, D = stack([featurize(c.smiles, parent_smiles, radius, n_bits, solvent) for c in pts])
    y = np.array([sign * float(c.score) for c in pts])
    sem = np.array([float(c.uncertainty) if c.uncertainty is not None else np.nan for c in pts])
    smi = [c.smiles for c in pts]
    order = list(range(n))
    random.Random(seed).shuffle(order)
    fold_of = [0] * n
    for rank, idx in enumerate(order):
        fold_of[idx] = rank % k
    mean = np.full(n, np.nan)
    sd = np.full(n, np.nan)
    for f in range(k):
        test = np.array([i for i in range(n) if fold_of[i] == f])
        train = np.array([i for i in range(n) if fold_of[i] != f])
        model = call_fit(make_surrogate(), F[train], D[train], y[train], sem[train], [smi[i] for i in train])
        m, s = call_predict(model, F[test], D[test], [smi[i] for i in test])
        mean[test], sd[test] = m, s
    yo = np.array([float(c.score) for c in pts])
    mean_o = sign * mean
    return CVResult(
        smiles=smi,
        y=yo,
        mean=mean_o,
        sd=sd,
        folds=fold_of,
        metrics=predictive_metrics(yo, mean_o, sd, sem, include_label_noise=include_label_noise),
    )


# ---- simulated active learning ------------------------------------------------------------------------------------


@dataclass
class ReplayResult:
    """One replay: what was bought each iteration and the best value found so far.

    `best_curve[0]` is the best of the initial batch; `best_curve[i]` the best after iteration `i`. Values are in the
    objective's own sense (the label as given), so for a minimisation a lower curve is better. `regret_curve` is the
    gap to the best label in the whole labelled set (0 = found it). `evaluations` counts labels bought, the initial
    batch included. `iterations_to_best` is the first iteration whose best equals the set's best, or None."""

    proposer: str
    seed: int
    initial: list[str]
    picks: list[list[str]]
    best_curve: list[float]
    regret_curve: list[float]
    evaluations: list[int]
    iterations_to_best: int | None
    stopped: str


def _best(values: Sequence[float], maximize: bool) -> float:
    return max(values) if maximize else min(values)


def replay(
    labels: dict[str, tuple[float, float | None]],
    make_proposer: Callable[[], Proposer],
    *,
    initial: Sequence[str],
    iterations: int,
    batch: int,
    maximize: bool = False,
    name: str = "proposer",
    seed: int = 0,
) -> ReplayResult:
    """Run `make_proposer()` against a retrospective labelled set `{canonical smiles: (value, sem)}`.

    It follows the real loop's contract (`al.run_loop`): `fit(history)` if the proposer has it, `propose(history,
    batch)`, drop anything already bought or unlabelled, "score" the rest from `labels`. A proposed molecule with no
    label is DROPPED, not invented: the set is the whole world a retrospective replay knows about, so build the
    proposer's candidate pool from it (`GPProposer(candidates=list(labels))`)."""
    if not labels:
        raise ValueError("a replay needs a labelled set")
    unknown = [s for s in initial if s not in labels]
    if unknown:
        raise ValueError(f"initial molecule(s) have no label: {unknown[:3]}")
    best_label = _best([v for v, _ in labels.values()], maximize)
    proposer = make_proposer()
    history = [
        ScoredCandidate(smiles=s, name=f"i{j}", score=labels[s][0], uncertainty=labels[s][1], n_poses=None, iteration=0)
        for j, s in enumerate(initial)
    ]
    bought = set(initial)
    best = _best([c.score for c in history], maximize)
    curve, regret, evals, picks = [best], [abs(best - best_label)], [len(history)], []
    reached = 0 if best == best_label else None
    stopped = "iterations"
    for it in range(1, iterations + 1):
        if hasattr(proposer, "fit"):
            proposer.fit(history)
        proposed = [s for s in proposer.propose(history, batch) if s in labels and s not in bought]
        proposed = list(dict.fromkeys(proposed))[:batch]
        if not proposed:
            stopped = "exhausted"
            break
        for j, s in enumerate(proposed):
            history.append(
                ScoredCandidate(
                    smiles=s,
                    name=f"c{it}-{j}",
                    score=labels[s][0],
                    uncertainty=labels[s][1],
                    n_poses=None,
                    iteration=it,
                )
            )
            bought.add(s)
        picks.append(proposed)
        best = _best([c.score for c in history], maximize)
        curve.append(best)
        regret.append(abs(best - best_label))
        evals.append(len(history))
        if reached is None and best == best_label:
            reached = it
    return ReplayResult(name, seed, list(initial), picks, curve, regret, evals, reached, stopped)


def compare_replays(
    labels: dict[str, tuple[float, float | None]],
    proposers: dict[str, Callable[[int], Proposer]],
    *,
    seeds: Sequence[int],
    n_initial: int,
    iterations: int,
    batch: int,
    maximize: bool = False,
) -> dict:
    """Paired comparison of proposers on one labelled set. `proposers` maps a name to a factory taking the seed. For
    each seed the initial batch (`n_initial` labelled molecules, a seeded draw) is identical across proposers, so a
    difference is the proposer and not the luck of the start.

    Returns `{"runs": {name: [ReplayResult]}, "summary": {name: {...}}}`; the summary has the mean regret after each
    iteration, the mean best value, how many seeds reached the set's best, and the mean iterations to it (over the seeds
    that did). Short replays that stop early are padded with their last value so seeds average over one length."""
    if n_initial < 1 or n_initial >= len(labels):
        raise ValueError("n_initial must leave something to find")
    pool = sorted(labels)
    runs: dict[str, list[ReplayResult]] = {n: [] for n in proposers}
    for seed in seeds:
        init = random.Random(seed).sample(pool, n_initial)
        for pname, factory in proposers.items():
            runs[pname].append(
                replay(
                    labels,
                    lambda f=factory, s=seed: f(s),
                    initial=init,
                    iterations=iterations,
                    batch=batch,
                    maximize=maximize,
                    name=pname,
                    seed=seed,
                )
            )

    def padded(curve: list[float]) -> list[float]:
        return curve + [curve[-1]] * (iterations + 1 - len(curve))

    summary = {}
    for pname, rs in runs.items():
        regret = np.array([padded(r.regret_curve) for r in rs])
        best = np.array([padded(r.best_curve) for r in rs])
        hit = [r.iterations_to_best for r in rs if r.iterations_to_best is not None]
        summary[pname] = {
            "n_seeds": len(rs),
            "mean_regret_curve": [float(v) for v in regret.mean(axis=0)],
            "mean_best_curve": [float(v) for v in best.mean(axis=0)],
            "final_mean_regret": float(regret[:, -1].mean()),
            "n_reached_best": len(hit),
            "mean_iterations_to_best": float(np.mean(hit)) if hit else None,
        }
    return {"runs": runs, "summary": summary}
