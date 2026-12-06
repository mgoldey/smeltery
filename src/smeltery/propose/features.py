"""Featurise a molecule for the surrogate: a Morgan fingerprint, and the relative descriptors of
`generate.substitution` against a series parent.

The fingerprint is a bit vector (Morgan/ECFP, radius 2, `n_bits` folded), the structural half of the feature; the
descriptors `(dMW, dcLogP, dTPSA)` are the continuous half, relative to the parent **by construction** (a molecule
against itself is exactly zeros, so the parent sits at the origin of the descriptor block). The two halves are
scored by different kernels (`gp.TanimotoRBFKernel`), so they are kept apart here rather than concatenated into one
array whose blocks a kernel could not tell apart.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from ..generate.substitution import relative_descriptors
from .solvent import Solvent
from .solvent import vector as solvent_vector

DEFAULT_RADIUS = 2
DEFAULT_N_BITS = 2048


@dataclass(frozen=True)
class Features:
    """One molecule's features. `fingerprint` is a 0/1 float array of length `n_bits`; `descriptors` is
    `(dMW, dcLogP, dTPSA)` against the series parent, then the solvent features when a solvent was given."""

    fingerprint: np.ndarray
    descriptors: np.ndarray


def morgan_fingerprint(smiles: str, radius: int = DEFAULT_RADIUS, n_bits: int = DEFAULT_N_BITS) -> np.ndarray:
    """A folded Morgan bit vector as a float array of 0.0/1.0. Raises on an unparseable SMILES."""
    from rdkit import Chem
    from rdkit.Chem import rdFingerprintGenerator

    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        raise ValueError(f"unparseable SMILES: {smiles!r}")
    gen = rdFingerprintGenerator.GetMorganGenerator(radius=int(radius), fpSize=int(n_bits))
    arr = np.zeros((int(n_bits),), dtype=np.float64)
    from rdkit.DataStructs import ConvertToNumpyArray

    ConvertToNumpyArray(gen.GetFingerprint(mol), arr)
    return arr


def featurize(
    smiles: str,
    parent_smiles: str,
    radius: int = DEFAULT_RADIUS,
    n_bits: int = DEFAULT_N_BITS,
    solvent: "str | Solvent | None" = None,
) -> Features:
    """Fingerprint and descriptors. With `solvent` (a name or a `solvent.Solvent`; `"vacuum"` is a legitimate value) the
    six solvent features are appended to the three relative descriptors, so `D` is `(dMW, dcLogP, dTPSA, *solvent)`;
    with None `D` is the three alone, as before. A set of labels in one solvent has constant solvent columns, which the
    surrogates standardise to nothing, so adding them is harmless there and informative when solvents are mixed."""
    desc = np.asarray(relative_descriptors(smiles, parent_smiles), dtype=np.float64)
    if solvent is not None:
        desc = np.concatenate([desc, solvent_vector(solvent)])
    return Features(fingerprint=morgan_fingerprint(smiles, radius, n_bits), descriptors=desc)


def stack(features: list[Features]) -> tuple[np.ndarray, np.ndarray]:
    """`(F, D)`: fingerprints `(m, n_bits)` and descriptors `(m, 3)` of a list of `Features`."""
    if not features:
        return np.zeros((0, DEFAULT_N_BITS)), np.zeros((0, 3))
    return (
        np.vstack([f.fingerprint for f in features]),
        np.vstack([f.descriptors for f in features]),
    )


def tanimoto(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Pairwise Tanimoto similarity between rows of two 0/1 fingerprint matrices, `(na, nb)`.

    T(x, y) = |x & y| / |x | y| = c / (a + b - c), with 0/0 defined as 1 (two empty fingerprints are identical)."""
    a = np.asarray(a, dtype=np.float64)
    b = np.asarray(b, dtype=np.float64)
    inter = a @ b.T
    sa = a.sum(axis=1, keepdims=True)
    sb = b.sum(axis=1, keepdims=True)
    union = sa + sb.T - inter
    with np.errstate(invalid="ignore", divide="ignore"):
        out = np.where(union > 0, inter / union, 1.0)
    return out


def tanimoto_distance(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """`1 - tanimoto`: a distance in [0, 1], 0 for identical fingerprints."""
    return 1.0 - tanimoto(a, b)
