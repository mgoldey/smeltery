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

from collections.abc import Sequence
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
    """GP regression with heteroscedastic (per-point) noise. `fit` then `predict` return posterior mean and sd, in the
    units of `y`. `smiles` is accepted for the `Surrogate` protocol and ignored: the kernel reads the fingerprints.

    Targets are standardised inside `fit` (zero mean, unit variance) and the posterior is scaled back, so the kernel
    amplitude `sigma_f` is in standard deviations of the data and means the same thing for an absorption maximum in nm
    as for an energy in kcal/mol. Without that a fixed `sigma_f` cannot express a label spread of tens of nm: the GP
    collapses to the mean and its `sd` is meaningless. `sem` and `noise_floor` are in the units of `y` and are scaled
    with it.

    With `optimize` (the default) `sigma_f` and the length scale are chosen from `sigma_grid` x `length_grid` by the
    log marginal likelihood of the data being fit, the per-point noise held fixed (it is measured, not learned).
    `kernel` is then the starting point and `kernel_` the one used. `optimize=False` uses `kernel` as given."""

    kernel: TanimotoRBFKernel = field(default_factory=TanimotoRBFKernel)
    noise_floor: float = 1.0
    optimize: bool = True
    sigma_grid: tuple[float, ...] = (0.3, 1.0, 3.0)
    length_grid: tuple[float, ...] = (0.5, 1.0, 2.0, 4.0)
    #: Set by `fit`.
    kernel_: TanimotoRBFKernel | None = None
    _F: np.ndarray | None = None
    _Dz: np.ndarray | None = None
    _y_mean: float = 0.0
    _y_scale: float = 1.0
    _alpha: np.ndarray | None = None  # K^{-1} (y - y_mean) / y_scale
    _L: np.ndarray | None = None  # Cholesky of (K + noise)
    _d_mean: np.ndarray | None = None
    _d_std: np.ndarray | None = None

    def _standardize(self, D: np.ndarray, fit: bool) -> np.ndarray:
        if fit:
            self._d_mean = D.mean(axis=0) if len(D) else np.zeros(D.shape[1])
            std = D.std(axis=0) if len(D) else np.ones(D.shape[1])
            self._d_std = np.where(std > 0, std, 1.0)
        return (D - self._d_mean) / self._d_std

    @staticmethod
    def _log_marginal_likelihood(K: np.ndarray, yz: np.ndarray) -> tuple[float, np.ndarray | None]:
        try:
            L = np.linalg.cholesky(K)
        except np.linalg.LinAlgError:
            return -np.inf, None
        a = np.linalg.solve(L.T, np.linalg.solve(L, yz))
        return float(-0.5 * yz @ a - np.log(np.diag(L)).sum() - 0.5 * len(yz) * np.log(2 * np.pi)), L

    def fit(
        self,
        F: np.ndarray,
        D: np.ndarray,
        y: np.ndarray,
        sem: np.ndarray | None = None,
        smiles: Sequence[str] | None = None,
    ) -> "GaussianProcess":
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
        spread = float(y.std()) if n > 1 else 0.0
        self._y_scale = spread if spread > 0 else 1.0
        yz = (y - self._y_mean) / self._y_scale
        if sem is None:
            var = np.full(n, self.noise_floor**2)
        else:
            sem = np.asarray(sem, dtype=np.float64).ravel()
            var = np.where(np.isfinite(sem) & (sem > self.noise_floor), sem**2, self.noise_floor**2)
        var = var / self._y_scale**2
        candidates = (
            [TanimotoRBFKernel(sg, ln) for sg in self.sigma_grid for ln in self.length_grid]
            if self.optimize
            else [self.kernel]
        )
        best = (-np.inf, None, None)
        for kern in candidates:
            lml, L = self._log_marginal_likelihood(kern(F, self._Dz, F, self._Dz) + np.diag(var), yz)
            if lml > best[0]:
                best = (lml, kern, L)
        if best[1] is None:  # no candidate factorised (pathological input): fall back to the given kernel, jittered
            kern = self.kernel
            best = (-np.inf, kern, np.linalg.cholesky(kern(F, self._Dz, F, self._Dz) + np.diag(var) + 1e-6 * np.eye(n)))
        _, self.kernel_, self._L = best
        self._alpha = np.linalg.solve(self._L.T, np.linalg.solve(self._L, yz))
        return self

    def predict(
        self, F: np.ndarray, D: np.ndarray, smiles: Sequence[str] | None = None
    ) -> tuple[np.ndarray, np.ndarray]:
        """Posterior `(mean, sd)` at the query points, in the units of `y`. Before `fit`, the prior: mean 0 and sd
        `kernel.sigma_f` (the data's scale is not known yet)."""
        F = np.asarray(F, dtype=np.float64)
        D = np.asarray(D, dtype=np.float64)
        if self._alpha is None:
            return np.zeros(len(F)), np.full(len(F), float(self.kernel.sigma_f))
        Dz = self._standardize(D, fit=False)
        Ks = self.kernel_(self._F, self._Dz, F, Dz)  # (n_train, n_query)
        mean = self._y_mean + self._y_scale * (Ks.T @ self._alpha)
        v = np.linalg.solve(self._L, Ks)
        kss = (self.kernel_.sigma_f**2) * np.ones(len(F))  # diag of k(x, x): Tanimoto(x,x)=1, RBF(0)=1
        var = np.maximum(kss - np.sum(v * v, axis=0), 0.0)
        return mean, self._y_scale * np.sqrt(var)
