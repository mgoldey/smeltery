"""Solvent features for the surrogates: what turns "this dye absorbs at X nm" into "...in this solvent".

An absorption maximum moves with the solvent (solvatochromism), by tens of nm for a push-pull azo dye, so a model that
learns from labels measured in different solvents, or that corrects a vacuum calculation to a measurement in solution,
needs the solvent as an input. A solvent is described by six numbers, appended to the descriptor block `D`
(`features.featurize(..., solvent=...)`):

    f_eps     (eps - 1) / (2 eps + 1)       the dielectric reaction-field function (bulk polarity)
    f_n       (n^2 - 1) / (2 n^2 + 1)       the same for the refractive index (dispersion / polarisability)
    ET_N      Reichardt's normalised ET(30)  (ET(30) - 30.7) / (63.1 - 30.7): water 1, tetramethylsilane 0
    alpha     Kamlet-Taft hydrogen-bond DONOR acidity
    beta      Kamlet-Taft hydrogen-bond ACCEPTOR basicity
    pi_star   Kamlet-Taft dipolarity / polarisability

`vacuum` is all zeros: the origin, as the series parent is the origin of the relative descriptors. It is how a gas-phase
calculation is described, and what a Δ-model's lower level is asked at (`multifidelity.DeltaSurrogate`).

**The table is not verified.** The values below are approximate literature values written from memory (dielectric
constants and refractive indices near 20-25 C; ET(30) and Kamlet-Taft parameters as commonly tabulated, which differ
by a few hundredths between compilations). They are good enough to order solvents by polarity and hydrogen bonding,
which is what a surrogate needs, and not good enough to quote. Check them against a source (and replace them with
`register(..., override=True)`) before relying on a number. An unknown solvent name is an error, never a guess.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

NAMES = ("f_eps", "f_n", "ET_N", "alpha", "beta", "pi_star")
ET_WATER, ET_TMS = 63.1, 30.7


class UnknownSolvent(KeyError):
    """The name is not in the table; `register` it with its values."""


@dataclass(frozen=True)
class Solvent:
    """A solvent from its measured properties. `et30` is Reichardt's ET(30) in kcal/mol."""

    name: str
    eps: float
    n: float
    et30: float
    alpha: float
    beta: float
    pi_star: float

    def vector(self) -> np.ndarray:
        return np.array(
            [
                (self.eps - 1.0) / (2.0 * self.eps + 1.0),
                (self.n**2 - 1.0) / (2.0 * self.n**2 + 1.0),
                (self.et30 - ET_TMS) / (ET_WATER - ET_TMS),
                self.alpha,
                self.beta,
                self.pi_star,
            ]
        )


VACUUM = Solvent("vacuum", 1.0, 1.0, ET_TMS, 0.0, 0.0, 0.0)  # f_eps = f_n = ET_N = 0 by construction

#: name: (eps, n, ET(30), alpha, beta, pi*). Approximate, from memory: see the module docstring.
_VALUES = {
    "water": (78.4, 1.333, 63.1, 1.17, 0.47, 1.09),
    "methanol": (32.7, 1.329, 55.4, 0.98, 0.66, 0.60),
    "ethanol": (24.5, 1.361, 51.9, 0.86, 0.75, 0.54),
    "acetonitrile": (35.9, 1.344, 45.6, 0.19, 0.40, 0.75),
    "dmso": (46.7, 1.479, 45.1, 0.00, 0.76, 1.00),
    "dmf": (36.7, 1.430, 43.2, 0.00, 0.69, 0.88),
    "acetone": (20.7, 1.359, 42.2, 0.08, 0.43, 0.71),
    "thf": (7.6, 1.407, 37.4, 0.00, 0.55, 0.58),
    "dichloromethane": (8.93, 1.424, 40.7, 0.13, 0.10, 0.82),
    "chloroform": (4.81, 1.446, 39.1, 0.20, 0.10, 0.58),
    "toluene": (2.38, 1.497, 33.9, 0.00, 0.11, 0.54),
    "benzene": (2.27, 1.501, 34.3, 0.00, 0.10, 0.59),
    "hexane": (1.88, 1.375, 31.0, 0.00, 0.00, -0.08),
    "cyclohexane": (2.02, 1.426, 30.9, 0.00, 0.00, 0.00),
    "diethyl ether": (4.33, 1.353, 34.5, 0.00, 0.47, 0.27),
    "ethyl acetate": (6.02, 1.372, 38.1, 0.00, 0.45, 0.55),
    "1,4-dioxane": (2.21, 1.422, 36.0, 0.00, 0.37, 0.55),
}
_ALIASES = {
    "h2o": "water",
    "meoh": "methanol",
    "etoh": "ethanol",
    "mecn": "acetonitrile",
    "ch3cn": "acetonitrile",
    "acn": "acetonitrile",
    "dcm": "dichloromethane",
    "ch2cl2": "dichloromethane",
    "chcl3": "chloroform",
    "et2o": "diethyl ether",
    "ether": "diethyl ether",
    "etoac": "ethyl acetate",
    "dioxane": "1,4-dioxane",
    "gas": "vacuum",
    "gas phase": "vacuum",
    "none": "vacuum",
}
SOLVENTS: dict[str, Solvent] = {"vacuum": VACUUM, **{k: Solvent(k, *v) for k, v in _VALUES.items()}}


def key(name: str) -> str:
    """The table key for a user's spelling: case and surrounding space ignored, common abbreviations (MeCN, DCM, ...)
    mapped. Does not check the table."""
    k = " ".join(str(name).lower().split())
    return _ALIASES.get(k, k)


def resolve(solvent: str | Solvent) -> Solvent:
    """The `Solvent` for a name (or the one passed). Unknown names raise `UnknownSolvent`, listing the known ones."""
    if isinstance(solvent, Solvent):
        return solvent
    found = SOLVENTS.get(key(solvent))
    if found is None:
        raise UnknownSolvent(f"unknown solvent {solvent!r}; known: {sorted(SOLVENTS)} (add one with `register`)")
    return found


def is_known(name: str) -> bool:
    return key(name) in SOLVENTS


def register(solvent: Solvent, *, override: bool = False) -> Solvent:
    """Add a solvent to the table. Replacing an existing entry (including correcting one of the approximate values
    above) needs `override=True`, so it is never done by accident."""
    k = key(solvent.name)
    if k in SOLVENTS and not override:
        raise ValueError(f"{k!r} is already in the table; pass override=True to replace it")
    SOLVENTS[k] = solvent
    return solvent


def vector(solvent: str | Solvent | None) -> np.ndarray:
    """The six features of `solvent` (None means vacuum)."""
    return (VACUUM if solvent is None else resolve(solvent)).vector()
