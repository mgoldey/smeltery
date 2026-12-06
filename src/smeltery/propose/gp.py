"""A Gaussian-process regressor on Morgan fingerprints + relative descriptors, with per-point noise.

Pure numpy, no scikit-learn: the training sets an active-learning loop produces are tens of points, so a dense
Cholesky solve is instant and the dependency is not worth it. The model is deliberately small and swappable (see
`propose.base.Surrogate`): an equivariant GNN can replace it behind the same `fit`/`predict` and be compared against
it on the same data.

Kernel: `k = sigma_f^2 * T(x, x') * RBF(d, d'; length)`, a product of a Tanimoto kernel on the fingerprints (the
structural similarity) and an RBF on the standardised relative descriptors (the continuous similarity). The product
is a valid kernel (a product of kernels is a kernel) and says "similar means similar in BOTH graph and property".

Per-point noise: the diagonal added to the Gram matrix is each label's own variance, `sem^2` (`alpha`), not one
global noise. A point measured with a large SEM pulls the posterior less than a well-measured one -- which is the
whole reason the records carry a SEM. A floor `noise_floor^2` keeps the matrix positive-definite when a SEM is zero,
missing, or from a single conformer (`n < 2`, SEM undefined).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .features import tanimoto


@dataclass
class TanimotoRBFKernel:
    """`sigma_f^2 * Tanimoto(F, F') * exp(-||Dz - Dz'||^2 / (2 length^2))`, Dz the standardised descriptors."""

    sigma_f: float = 1.0
    length: float = 1.0

    def __call__(self, fa: np.ndarray, da: np.ndarray, fb: np.ndarray, db: np.ndarray) -> np.ndarray:
        t = tanimoto(fa, fb)
        sq = np.sum(da * da, axis=1)[:, None] + np.sum(db * db, axis=1)[None, :] - 2.0 * (da @ db.T)
        np.maximum(sq, 0.0, out=sq)
        rbf = np.exp(-sq / (2.0 * self.length**2))
        return (self.sigma_f**2) * t * rbf


@dataclass
class GaussianProcess:
    """GP regression with heteroscedastic (per-point) noise. `fit` then `predict` return posterior mean and sd."""

    kernel: TanimotoRBFKernel = field(default_factory=TanimotoRBFKernel)
    noise_floor: float = 1.0
    #: Set by `fit`.
    _F: np.ndarray | None = None
    _Dz: np.ndarray | None = None
    _y_mean: float = 0.0
    _alpha: np.ndarray | None = None  # K^{-1} (y - y_mean)
    _L: np.ndarray | None = None  # Cholesky of (K + noise)
    _d_mean: np.ndarray | None = None
    _d_std: np.ndarray | None = None

    def _standardize(self, D: np.ndarray, fit: bool) -> np.ndarray:
        if fit:
            self._d_mean = D.mean(axis=0) if len(D) else np.zeros(D.shape[1])
            std = D.std(axis=0) if len(D) else np.ones(D.shape[1])
            self._d_std = np.where(std > 0, std, 1.0)
        return (D - self._d_mean) / self._d_std

    def fit(self, F: np.ndarray, D: np.ndarray, y: np.ndarray, sem: np.ndarray | None = None) -> "GaussianProcess":
        """Condition on `F` (fingerprints), `D` (descriptors), targets `y`, and per-point SEMs `sem`
        (None -> all at the floor). A non-finite SEM (single-conformer point) falls back to the floor."""
        F = np.asarray(F, dtype=np.float64)
        D = np.asarray(D, dtype=np.float64)
        y = np.asarray(y, dtype=np.float64).ravel()
        n = len(y)
        if n == 0:
            raise ValueError("a GP cannot be fit on no points")
        self._F = F
        self._Dz = self._standardize(D, fit=True)
        self._y_mean = float(y.mean())
        if sem is None:
            var = np.full(n, self.noise_floor**2)
        else:
            sem = np.asarray(sem, dtype=np.float64).ravel()
            var = np.where(np.isfinite(sem) & (sem > self.noise_floor), sem**2, self.noise_floor**2)
        K = self.kernel(F, self._Dz, F, self._Dz) + np.diag(var)
        self._L = np.linalg.cholesky(K)
        self._alpha = np.linalg.solve(self._L.T, np.linalg.solve(self._L, y - self._y_mean))
        return self

    def predict(self, F: np.ndarray, D: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Posterior `(mean, sd)` at the query points. Before `fit`, the prior: the empty-data mean 0 and the
        kernel's prior sd `sigma_f`."""
        F = np.asarray(F, dtype=np.float64)
        D = np.asarray(D, dtype=np.float64)
        if self._alpha is None:
            prior_sd = np.full(len(F), float(self.kernel.sigma_f))
            return np.zeros(len(F)), prior_sd
        Dz = self._standardize(D, fit=False)
        Ks = self.kernel(self._F, self._Dz, F, Dz)  # (n_train, n_query)
        mean = self._y_mean + Ks.T @ self._alpha
        v = np.linalg.solve(self._L, Ks)
        kss = (self.kernel.sigma_f**2) * np.ones(len(F))  # diag of k(x, x): Tanimoto(x,x)=1, RBF(0)=1
        var = np.maximum(kss - np.sum(v * v, axis=0), 0.0)
        return mean, np.sqrt(var)
