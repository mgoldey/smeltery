"""The surrogate boundary: what the batch selector and the GP proposer depend on, so the GP can be swapped.

A `Surrogate` is any regressor with `fit(F, D, y, sem, smiles)` and `predict(F, D, smiles) -> (mean, sd)`. `F` and
`D` are the fingerprint and relative-descriptor blocks (`features.stack`), which is all a kernel model needs. `smiles`
is the canonical SMILES of each row, in the same order, so a model that learns its own representation (a message-
passing or equivariant network that builds a graph or reads conformers) is given the molecules and does not have to
smuggle them in at construction. `GaussianProcess` ignores it.

`smiles` is optional on both methods: a surrogate written before it existed, whose methods take only the arrays, still
works (`call_fit` / `call_predict` pass it only to a surrogate that accepts it).
"""

from __future__ import annotations

import inspect
from collections.abc import Sequence
from typing import Protocol, runtime_checkable

import numpy as np


@runtime_checkable
class Surrogate(Protocol):
    def fit(
        self,
        F: np.ndarray,
        D: np.ndarray,
        y: np.ndarray,
        sem: np.ndarray | None = None,
        smiles: Sequence[str] | None = None,
    ) -> "Surrogate": ...

    def predict(
        self, F: np.ndarray, D: np.ndarray, smiles: Sequence[str] | None = None
    ) -> tuple[np.ndarray, np.ndarray]:
        """Posterior/predictive `(mean, sd)` at the query points."""
        ...


def accepts_smiles(fn) -> bool:
    """True when callable `fn` takes a `smiles` keyword (or `**kwargs`)."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return "smiles" in params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())


def call_fit(surrogate: Surrogate, F, D, y, sem, smiles: Sequence[str]) -> Surrogate:
    """`surrogate.fit(...)`, handing it `smiles` only when it accepts them."""
    if accepts_smiles(surrogate.fit):
        return surrogate.fit(F, D, y, sem, smiles=list(smiles))
    return surrogate.fit(F, D, y, sem)


def call_predict(surrogate: Surrogate, F, D, smiles: Sequence[str]) -> tuple[np.ndarray, np.ndarray]:
    if accepts_smiles(surrogate.predict):
        return surrogate.predict(F, D, smiles=list(smiles))
    return surrogate.predict(F, D)
