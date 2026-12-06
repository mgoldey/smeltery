"""The surrogate boundary: what the batch selector and the GP proposer depend on, so the GP can be swapped.

A `Surrogate` is any regressor with `fit(F, D, y, sem)` and `predict(F, D) -> (mean, sd)` over the two feature
blocks (`features.stack`). `GaussianProcess` is the one that ships; an equivariant GNN that learns its own
representation can implement the same two methods (ignoring `F`/`D` and reading SMILES it was given at construction,
or consuming the fingerprints directly) and be dropped into `GPProposer(surrogate=...)` and compared against the GP
on the identical loop, which is the point of keeping the boundary this narrow.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

import numpy as np


@runtime_checkable
class Surrogate(Protocol):
    def fit(self, F: np.ndarray, D: np.ndarray, y: np.ndarray, sem: np.ndarray | None = None) -> "Surrogate": ...

    def predict(self, F: np.ndarray, D: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Posterior/predictive `(mean, sd)` at the query points."""
        ...
