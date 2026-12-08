"""`GPProposer`: the active-learning proposer behind smeltery's `al.Proposer` boundary.

It wires the pieces together into one `propose(history, n) -> [SMILES]`:

1. **Candidate enumeration** (once, cached): `generate.enumerate.enumerate_with_report` off the parent, filtered to
   a **congeneric pool** (`congeneric.congeneric_pool`) -- the analogues that share the parent's scaffold, the only
   set on which relative descriptors and paired scores are comparable.
2. **Fit the surrogate** on the scored history: the Gaussian process on Morgan fingerprints + relative descriptors,
   with **per-point noise from each label's SEM** (`gp.GaussianProcess`). A point the loop could not score
   (`score is None`) is dropped; a point with no SEM or a single-conformer SEM falls to the GP's noise floor.
3. **Score the unscored pool** with the posterior and pick a **diverse batch by expected improvement**
   (`acquisition`): EI over the best score so far (minimisation), made a batch by greedy fingerprint-distance
   diversity, kept away from everything already scored.

`fit` and `propose` are the protocol; `predict_record` exposes the posterior for the excited-state record's
`prediction` slot (the model's call BEFORE the calculation). The surrogate is injected (`surrogate=`), so an
equivariant GNN implementing `propose.base.Surrogate` replaces the GP without touching the loop -- `compare_surrogates`
scores two of them on the same history for the swap the design calls for.

Objective sense: paired ΔΔE is a MINIMISATION (lower is better); a quantity where higher is better is handled with
`maximize=True`, which negates targets before the GP and the EI see them.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from ..al import ScoredCandidate
from . import acquisition
from .base import Surrogate, call_fit, call_predict
from .congeneric import DEFAULT_MIN_CORE_FRACTION, congeneric_pool
from .features import DEFAULT_N_BITS, DEFAULT_RADIUS, Features, featurize, stack
from .gp import GaussianProcess


@dataclass
class GPProposer:
    """A GP-surrogate active-learning proposer. `parent_smiles` anchors the series; the candidate pool is enumerated
    and filtered once, then scored every iteration."""

    parent_smiles: str
    substituents: dict[str, str] | None = None
    site_smarts: str = "[cH:1]"
    max_candidates: int = 200
    min_core_fraction: float = DEFAULT_MIN_CORE_FRACTION
    require_same_scaffold: bool = False
    #: E/Z (and R/S) isomers of one molecule are not congeneric ANALOGUES: for an azo dye the Z form is a different
    #: absorber (a photoswitch question, not a substituent scan), so they are left out unless asked for.
    include_stereo: bool = False
    #: A fixed candidate list that replaces enumeration (a retrospective replay over a labelled set, or a hand-picked
    #: series). Still filtered to the congeneric pool, so what is proposed is what a loop could have enumerated.
    candidates: list[str] | None = None
    maximize: bool = False
    xi: float = 0.0
    diversity_gamma: float = 1.0
    radius: int = DEFAULT_RADIUS
    n_bits: int = DEFAULT_N_BITS
    seed: int = 0
    surrogate: Surrogate | None = None
    #: The solvent the labels are for (a name in `propose.solvent`): its features join the descriptors of every history
    #: point and candidate. One solvent per proposer, so they are constant here; they matter to a surrogate that was
    #: pretrained on, or Δ-corrects towards, labels in several solvents.
    solvent: str | None = None
    #: Filled lazily by `_ensure_pool`.
    _pool: list[str] | None = None
    _features: dict[str, Features] = field(default_factory=dict)
    _fitted: Surrogate | None = None

    def __post_init__(self) -> None:
        self.seeds = {"gp": int(self.seed)}

    # ---- the candidate pool ---------------------------------------------------------------------------------

    def _new_surrogate(self) -> Surrogate:
        return self.surrogate if self.surrogate is not None else GaussianProcess()

    def _ensure_pool(self) -> list[str]:
        if self._pool is not None:
            return self._pool
        if self.candidates is not None:
            raw = list(self.candidates)
        else:
            from ..generate.enumerate import enumerate_with_report
            from ..generate.substitutional import COMMON_SUBSTITUENTS

            isomers, _ = enumerate_with_report(
                self.parent_smiles,
                substituents=self.substituents or COMMON_SUBSTITUENTS,
                site_smarts=self.site_smarts,
                include_stereo=self.include_stereo,
                max_candidates=self.max_candidates,
            )
            raw = [iso.canonical for iso in isomers]
        report = congeneric_pool(
            self.parent_smiles,
            raw,
            min_core_fraction=self.min_core_fraction,
            require_same_scaffold=self.require_same_scaffold,
        )
        self.pool_report = report
        self._pool = report.pool
        return self._pool

    def _feat(self, smiles: str) -> Features:
        f = self._features.get(smiles)
        if f is None:
            f = featurize(smiles, self.parent_smiles, self.radius, self.n_bits, self.solvent)
            self._features[smiles] = f
        return f

    # ---- the Proposer protocol ------------------------------------------------------------------------------

    def fit(self, history: list[ScoredCandidate]) -> None:
        """Fit the surrogate on every scored point (`score is not None`). With fewer than two the model stays the
        prior; EI then falls back to pure exploration (the diverse pick below)."""
        self._ensure_pool()
        scored = [c for c in history if c.score is not None and np.isfinite(c.score)]
        if len(scored) < 2:
            self._fitted = None
            return
        feats = [self._feat(c.smiles) for c in scored]
        F, D = stack(feats)
        sign = -1.0 if self.maximize else 1.0
        y = np.array([sign * float(c.score) for c in scored])
        sem = np.array([float(c.uncertainty) if c.uncertainty is not None else np.nan for c in scored])
        self._fitted = call_fit(self._new_surrogate(), F, D, y, sem, [c.smiles for c in scored])

    def propose(self, history: list[ScoredCandidate], n: int) -> list[str]:
        """Up to `n` SMILES from the unscored congeneric pool, chosen by diverse expected improvement."""
        if n <= 0:
            return []
        pool = self._ensure_pool()
        if self._fitted is None and not any(c.score is not None for c in history):
            self.fit(history)  # allow propose() without an explicit fit() (the loop calls fit first, tests may not)
        from .congeneric import _canonical

        parent_canon = _canonical(self.parent_smiles)
        scored_smiles = {c.smiles for c in history if c.score is not None}
        blocked = scored_smiles | ({parent_canon} if parent_canon else set())
        candidates = [s for s in pool if s not in blocked]
        if not candidates:
            return []
        feats = [self._feat(s) for s in candidates]
        F, D = stack(feats)
        if self._fitted is None:
            # no model yet: explore. EI uniform, so select_batch returns the most diverse spread.
            ei = np.ones(len(candidates))
        else:
            mean, sd = call_predict(self._fitted, F, D, candidates)
            finite = [sign_fix(self.maximize, c.score) for c in history if c.score is not None and np.isfinite(c.score)]
            y_best = min(finite) if finite else float(mean.min())
            ei = acquisition.expected_improvement(mean, sd, y_best, xi=self.xi)
        picked_fps = None
        if scored_smiles:
            picked_fps = np.vstack([self._feat(s).fingerprint for s in scored_smiles])
        idx = acquisition.select_batch(ei, F, n, gamma=self.diversity_gamma, picked_fingerprints=picked_fps)
        return [candidates[i] for i in idx]

    # ---- exposing the posterior ----------------------------------------------------------------------------

    def predict_record(self, smiles: str, quantity: str) -> dict:
        """The model's prediction for `smiles`, shaped for `excited_record.with_prediction` -- the call made BEFORE
        the calculation. `mean`/`std` are in the objective's own sense (un-negated for a maximise objective)."""
        f = self._feat(smiles)
        F, D = stack([f])
        model = self._new_surrogate() if self._fitted is None else self._fitted
        mean, sd = (
            call_predict(model, F, D, [smiles]) if self._fitted is not None else (np.zeros(1), np.full(1, np.nan))
        )
        m = float(mean[0]) * (-1.0 if self.maximize else 1.0)
        return {
            "quantity": quantity,
            "mean": m,
            "std": float(sd[0]),
            "model": {"kind": "gp", "surrogate": type(model).__name__, "seed": int(self.seed)},
        }


def sign_fix(maximize: bool, score: float) -> float:
    return (-1.0 if maximize else 1.0) * float(score)


def compare_surrogates(
    history: list[ScoredCandidate],
    surrogates: dict[str, Surrogate],
    *,
    parent_smiles: str,
    maximize: bool = False,
    radius: int = DEFAULT_RADIUS,
    n_bits: int = DEFAULT_N_BITS,
    solvent: str | None = None,
) -> dict[str, dict]:
    """Leave-one-out predictive error of each surrogate on the SAME scored history -- the head-to-head the design
    calls for when an equivariant GNN is a candidate to replace the GP. Returns `{name: {n, mae, rmse}}` over the
    points that had at least one other point to train on. Features are computed once; each surrogate is refit per
    held-out point (cheap for AL-sized sets)."""
    scored = [c for c in history if c.score is not None and np.isfinite(c.score)]
    sign = -1.0 if maximize else 1.0
    feats = [featurize(c.smiles, parent_smiles, radius, n_bits, solvent) for c in scored]
    F, D = stack(feats)
    y = np.array([sign * float(c.score) for c in scored])
    sem = np.array([float(c.uncertainty) if c.uncertainty is not None else np.nan for c in scored])
    out: dict[str, dict] = {}
    for name, surr in surrogates.items():
        errs = []
        for i in range(len(scored)):
            mask = np.arange(len(scored)) != i
            if mask.sum() < 1:
                continue
            smi = [c.smiles for c in scored]
            fit = call_fit(
                _clone(surr), F[mask], D[mask], y[mask], sem[mask], [s for s, m in zip(smi, mask, strict=True) if m]
            )
            mean, _ = call_predict(fit, F[i : i + 1], D[i : i + 1], [smi[i]])
            errs.append(abs(float(mean[0]) - y[i]))
        if errs:
            e = np.asarray(errs)
            out[name] = {"n": len(errs), "mae": float(e.mean()), "rmse": float(np.sqrt((e**2).mean()))}
        else:
            out[name] = {"n": 0, "mae": None, "rmse": None}
    return out


def _clone(surr: Surrogate) -> Surrogate:
    import copy

    if isinstance(surr, GaussianProcess):
        kernel = type(surr.kernel)(surr.kernel.sigma_f, surr.kernel.length)
        return GaussianProcess(kernel=kernel, noise_floor=surr.noise_floor)
    return copy.deepcopy(surr)
