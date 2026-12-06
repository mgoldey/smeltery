"""Multi-fidelity (Δ-) learning: predict the correction from a cheaper level to a costlier one, not the costlier value.

Labels come at levels: a cheap method tier, TDDFT, the lab. The cheap one is plentiful and carries most of the signal;
the costly one differs from it by something smoother (a systematic offset, a substituent-dependent shift) that a few
labels can learn. `DeltaSurrogate` fits `base` on the lower level, then `delta` on `high - base`:

    prediction = base(x) + delta(x)        sd = sqrt(sd_base^2 + sd_delta^2)

Residuals are formed honestly. A top-level molecule that ALSO has a lower-level label uses it directly,
`residual = y_high - y_low`, with noise `sqrt(sem_high^2 + sem_low^2)`. One that does not uses the base model's
prediction, `residual = y_high - base(x)`, with noise `sqrt(sem_high^2 + sd_base(x)^2)`: the base's own uncertainty
enters the delta's noise, so a bad base prediction is not trusted as an exact offset. (A base trained on a molecule is
never asked to predict that same molecule, which would shrink the residual.)

It is a `Surrogate` itself, so it drops into `GPProposer(surrogate=...)`, `cross_validate` and `replay`, and levels
nest:
`DeltaSurrogate(base=DeltaSurrogate(base=cheap_model, ...), ...)` is cheap -> TDDFT -> lab. `chain` builds that.

The top-level labels are what `fit` receives (the loop's history); the lower levels are loaded with `set_lower` and
kept.
A cross-validation of a `DeltaSurrogate` holds out top-level points only: every molecule's cheap label stays available,
which is the situation the method is for (the cheap tier is run on every candidate), so state that when quoting it.
"""

from __future__ import annotations

import copy
import math
from collections.abc import Sequence
from dataclasses import dataclass, field

import numpy as np

from .base import Surrogate, call_fit, call_predict
from .features import featurize, stack
from .labelsets import canonical


def _canon_all(smiles: Sequence[str]) -> list[str]:
    out = []
    for s in smiles:
        c = canonical(s)
        if c is None:
            raise ValueError(f"unparseable SMILES: {s!r}")
        out.append(c)
    return out


@dataclass
class DeltaSurrogate:
    """`base` is fit on the lower level; `delta` (default: a copy of `base`) on the residual of the level above it.
    `parent_smiles` anchors the descriptors of the lower-level molecules.

    Solvent: the lower level's labels may carry a solvent (`set_lower(solvent=...)`; a vacuum calculation is
    `"vacuum"`). The base is always asked its question in THAT solvent, `base_solvent` (default: the lower level's
    single solvent), never in the top level's, so what the delta learns includes the move between solvents:
    `measured in acetonitrile - computed in vacuum`. The base's inputs are built here from the SMILES, so they do not
    depend on the `F` and `D` the caller hands the delta (which carry the target solvent)."""

    base: Surrogate
    parent_smiles: str
    delta: Surrogate | None = None
    base_solvent: str | None = None
    #: Lower-level labels `(canonical smiles, y, sem, solvent)`, set by `set_lower`.
    _low: tuple[list[str], np.ndarray, np.ndarray, list[str | None]] | None = field(default=None, repr=False)
    _base_fit: Surrogate | None = field(default=None, repr=False)
    _delta_fit: Surrogate | None = field(default=None, repr=False)
    _ask: str | None = field(default=None, repr=False)
    #: Set by `fit`: how many top-level residuals came from a paired lower label.
    n_paired_: int = 0

    def set_lower(
        self,
        smiles: Sequence[str],
        y: Sequence[float],
        sem: Sequence[float | None] | None = None,
        solvent: str | Sequence[str | None] | None = None,
    ) -> "DeltaSurrogate":
        y = np.asarray(y, dtype=np.float64).ravel()
        if len(smiles) != len(y) or len(y) == 0:
            raise ValueError("set_lower needs the same non-zero number of SMILES and labels")
        s = np.full(len(y), np.nan) if sem is None else np.array([np.nan if v is None else v for v in sem], float)
        sol = [solvent] * len(y) if solvent is None or isinstance(solvent, str) else list(solvent)
        if len(sol) != len(y):
            raise ValueError(f"{len(sol)} solvents for {len(y)} labels")
        self._low = (_canon_all(smiles), y, s, sol)
        return self

    def _features(self, smiles: Sequence[str], solvents: Sequence[str | None]):
        return stack([featurize(m, self.parent_smiles, solvent=so) for m, so in zip(smiles, solvents, strict=True)])

    def _ask_solvent(self) -> str | None:
        """The solvent the base is queried in: `base_solvent`, else the lower level's one solvent."""
        if self.base_solvent is not None:
            return self.base_solvent
        seen = {so for so in self._low[3]}
        if len(seen) > 1:
            raise ValueError(f"the lower level has labels in {sorted(map(str, seen))}: say which the base answers for")
        return next(iter(seen))

    def fit(
        self,
        F: np.ndarray,
        D: np.ndarray,
        y: np.ndarray,
        sem: np.ndarray | None = None,
        smiles: Sequence[str] | None = None,
    ) -> "DeltaSurrogate":
        if self._low is None:
            raise ValueError("DeltaSurrogate has no lower-level labels: call `set_lower` first")
        if smiles is None:
            raise ValueError("DeltaSurrogate pairs molecules across levels: `smiles` is required")
        y = np.asarray(y, dtype=np.float64).ravel()
        n_high = np.zeros(len(y)) if sem is None else np.nan_to_num(np.asarray(sem, dtype=np.float64).ravel())
        low_smi, low_y, low_sem, low_sol = self._low
        Fl, Dl = self._features(low_smi, low_sol)
        self._ask = self._ask_solvent()
        self._base_fit = call_fit(copy.deepcopy(self.base), Fl, Dl, low_y, low_sem, low_smi)
        high = _canon_all(smiles)
        mean_b, sd_b = self._ask_base(high)
        positions: dict[str, list[int]] = {}
        for i, s in enumerate(low_smi):
            positions.setdefault(s, []).append(i)
        resid = np.empty(len(y))
        noise = np.empty(len(y))
        paired = 0
        for j, s in enumerate(high):
            where = positions.get(s, [])
            if len(where) == 1:  # exactly one lower label: the difference is exact; several is ambiguous, so unpaired
                i = where[0]
                resid[j] = y[j] - low_y[i]
                noise[j] = math.hypot(n_high[j], 0.0 if not math.isfinite(low_sem[i]) else low_sem[i])
                paired += 1
            else:
                resid[j] = y[j] - mean_b[j]
                noise[j] = math.hypot(n_high[j], sd_b[j])
        self.n_paired_ = paired
        proto = self.delta if self.delta is not None else self.base
        self._delta_fit = call_fit(copy.deepcopy(proto), F, D, resid, noise, high)
        return self

    def _ask_base(self, smiles: Sequence[str]) -> tuple[np.ndarray, np.ndarray]:
        F, D = self._features(smiles, [self._ask] * len(smiles))
        return call_predict(self._base_fit, F, D, list(smiles))

    def predict(
        self, F: np.ndarray, D: np.ndarray, smiles: Sequence[str] | None = None
    ) -> tuple[np.ndarray, np.ndarray]:
        if self._delta_fit is None:
            raise ValueError("DeltaSurrogate is not fitted")
        if smiles is None:
            raise ValueError("DeltaSurrogate needs `smiles` to predict")
        smi = _canon_all(smiles)
        mb, sb = self._ask_base(smi)
        md, sd = call_predict(self._delta_fit, F, D, smi)
        return mb + md, np.hypot(sb, sd)


def chain(
    levels: Sequence[tuple],
    model: Surrogate,
    parent_smiles: str,
) -> Surrogate:
    """A cheap -> ... -> top-minus-one stack from `levels` (lowest fidelity first, each `(smiles, y, sem)`), as the
    `Surrogate` to hand the top-level labels to. A level may be `(smiles, y, sem, solvent)` to carry its solvent.
    `model` is the prototype every level is copied from. One level is just a `DeltaSurrogate` over it; none is `model`
    itself."""
    if not levels:
        return copy.deepcopy(model)
    top: Surrogate = copy.deepcopy(model)
    for level in levels:  # level i's labels are the "lower" data of the i-th wrapper
        top = DeltaSurrogate(base=top, parent_smiles=parent_smiles, delta=copy.deepcopy(model)).set_lower(*level)
    return top


def levels_from_records(
    records: Sequence[dict], quantity: str, order: Sequence[str], *, measured: str | None = "measured"
) -> dict[str, tuple[list[str], list[float], list[float | None]]]:
    """Group `smeltery.excited/1` records into fidelity levels: one per `method_tier.id` in `order` (lowest fidelity
    first; a tier not in `order` is ignored), plus the lab values under the name `measured` (None to skip them) when
    `measured` is given. Returns `{level: (smiles, y, sem)}`, only for levels that have labels; `chain` takes the
    lower levels in `order` and the top level goes to the proposer as its history."""
    from ..excited_record import label

    out: dict[str, tuple[list[str], list[float], list[float | None]]] = {}

    def add(level: str, rec: dict, source: str) -> None:
        v, s, _ = label(rec, quantity, source)
        if v is None:
            return
        smi, y, sem = out.setdefault(level, ([], [], []))
        smi.append(rec["smiles"])
        y.append(v)
        sem.append(s)

    for rec in records:
        tier = (rec.get("method_tier") or {}).get("id")
        if tier in order:
            add(tier, rec, "computed")
        if measured is not None:
            add(measured, rec, "measured")
    return out
