"""Batch selection: expected improvement, made a batch by greedy fingerprint-distance diversity.

Expected improvement over the best-so-far `y_best`, for a MINIMISATION objective (lower is better, as the funnel's
paired ΔΔE is; a maximisation objective is handled by negating `y` and `y_best` before calling):

    improvement I = y_best - mu                       (how much below the incumbent)
    EI = sd * (z * Phi(z) + phi(z)),  z = I / sd       (standard closed form)
    EI = max(I, 0)                                     when sd = 0

A single-point acquisition would pick the one best candidate; a BATCH that just took the top-`k` EI would pick `k`
near-duplicates, because EI is highest in one neighbourhood. So the batch is grown greedily: take the highest-EI
candidate, then repeatedly take the candidate maximising `EI * (min Tanimoto distance to those already picked)^gamma`
-- EI tempered by how far it is, in fingerprint space, from the batch so far. `gamma` sets how hard diversity
pushes (0 = pure top-EI, larger = more spread). This is a cheap, deterministic stand-in for a true batch-EI /
local-penalisation acquisition; it needs only the posterior and the fingerprints the GP already has.
"""

from __future__ import annotations

import math

import numpy as np

from .features import tanimoto_distance


def _norm_pdf(z: np.ndarray) -> np.ndarray:
    return np.exp(-0.5 * z * z) / math.sqrt(2.0 * math.pi)


def _norm_cdf(z: np.ndarray) -> np.ndarray:
    from math import erf, sqrt

    return np.array([0.5 * (1.0 + erf(float(v) / sqrt(2.0))) for v in np.ravel(z)]).reshape(np.shape(z))


def expected_improvement(mean: np.ndarray, sd: np.ndarray, y_best: float, xi: float = 0.0) -> np.ndarray:
    """EI for minimisation, one value per candidate. `xi >= 0` is an exploration margin (require improving on
    `y_best - xi`). A candidate with sd 0 gets its plain improvement, floored at 0."""
    mean = np.asarray(mean, dtype=np.float64).ravel()
    sd = np.asarray(sd, dtype=np.float64).ravel()
    improvement = (y_best - xi) - mean
    out = np.where(sd > 0, 0.0, np.maximum(improvement, 0.0))
    pos = sd > 0
    if np.any(pos):
        z = improvement[pos] / sd[pos]
        out[pos] = sd[pos] * (z * _norm_cdf(z) + _norm_pdf(z))
    return np.maximum(out, 0.0)


def select_batch(
    ei: np.ndarray,
    fingerprints: np.ndarray,
    k: int,
    *,
    gamma: float = 1.0,
    picked_fingerprints: np.ndarray | None = None,
) -> list[int]:
    """Indices of a diverse batch of `k`, greedily maximising `EI * (min fingerprint distance to the batch)^gamma`.

    `picked_fingerprints` are fingerprints already in the campaign (earlier iterations); the first pick is kept away
    from them too. Returns fewer than `k` only when fewer candidates exist. Ties break on index, so it is
    deterministic."""
    ei = np.asarray(ei, dtype=np.float64).ravel()
    F = np.asarray(fingerprints, dtype=np.float64)
    m = len(ei)
    k = min(int(k), m)
    if k <= 0:
        return []
    # distance from each candidate to the nearest already-selected point (campaign history + this batch)
    if picked_fingerprints is not None and len(picked_fingerprints):
        min_dist = tanimoto_distance(F, np.asarray(picked_fingerprints, dtype=np.float64)).min(axis=1)
    else:
        min_dist = np.ones(m)
    chosen: list[int] = []
    available = set(range(m))
    for _ in range(k):
        if not chosen:
            score = ei.copy()  # first pick is pure EI (tempered by distance to history if any)
            if picked_fingerprints is not None and len(picked_fingerprints):
                score = ei * np.power(np.clip(min_dist, 0.0, 1.0), gamma)
        else:
            score = ei * np.power(np.clip(min_dist, 0.0, 1.0), gamma)
        best = max(available, key=lambda i: (score[i], -i))
        chosen.append(best)
        available.discard(best)
        if available:
            d_new = tanimoto_distance(F[list(available)], F[best : best + 1]).ravel()
            for idx, i in zip(sorted(available), d_new, strict=True):
                min_dist[idx] = min(min_dist[idx], i)
    return chosen
