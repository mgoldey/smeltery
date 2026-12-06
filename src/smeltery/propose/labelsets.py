"""Labelled sets that are not the active-learning history: a large external set for pretraining, or the labels of a
cheaper method tier. Canonicalised, de-duplicated, content-addressed, and checked for overlap with the molecules a
model will be judged on.

smeltery ships no dataset. A public absorption set must be obtained by the user, and its licence checked before it is
used or redistributed; this module only reads what it is given.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class LabelSet:
    """Canonical-SMILES-keyed labels: `smiles`, `y`, `sem` (None where there is
    none), and what was lost reading them."""

    smiles: list[str]
    y: list[float]
    sem: list[float | None]
    n_unparseable: int = 0
    n_nonfinite: int = 0
    n_duplicates_merged: int = 0

    def __len__(self) -> int:
        return len(self.smiles)

    @property
    def sha256(self) -> str:
        """Content address of the labels (order-independent): `[smiles, y, sem]` rows, sorted."""
        rows = sorted([s, v, e] for s, v, e in zip(self.smiles, self.y, self.sem, strict=True))
        return hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest()


def canonical(smiles: str) -> str | None:
    from rdkit import Chem

    mol = Chem.MolFromSmiles(smiles)
    return None if mol is None else Chem.MolToSmiles(mol)


def make_labelset(rows: Iterable[tuple[str, float, float | None]]) -> LabelSet:
    """Canonicalise `(smiles, value, sem)` rows. Unparseable SMILES and non-finite values are dropped and COUNTED.
    Repeated molecules are merged to their mean; the merged SEM is the standard error of the repeats when there are two
    or more (else the largest given SEM, and None when none was given)."""
    groups: dict[str, list[tuple[float, float | None]]] = {}
    bad_smiles = bad_value = 0
    for smi, value, sem in rows:
        can = canonical(smi)
        if can is None:
            bad_smiles += 1
            continue
        try:
            v = float(value)
        except (TypeError, ValueError):
            bad_value += 1
            continue
        if not math.isfinite(v):
            bad_value += 1
            continue
        s = None if sem is None or not math.isfinite(float(sem)) else float(sem)
        groups.setdefault(can, []).append((v, s))
    smiles, y, sems, merged = [], [], [], 0
    for can in sorted(groups):
        vals = groups[can]
        mean = sum(v for v, _ in vals) / len(vals)
        if len(vals) > 1:
            merged += len(vals) - 1
            var = sum((v - mean) ** 2 for v, _ in vals) / (len(vals) - 1)
            sem = math.sqrt(var / len(vals))
        else:
            given = [s for _, s in vals if s is not None]
            sem = max(given) if given else None
        smiles.append(can)
        y.append(mean)
        sems.append(sem)
    return LabelSet(smiles, y, sems, bad_smiles, bad_value, merged)


def load_labels(
    path: str | Path,
    *,
    smiles_col: str = "smiles",
    value_col: str,
    sem_col: str | None = None,
    delimiter: str = ",",
) -> LabelSet:
    """Read a delimited file with a header into a `LabelSet` (see `make_labelset` for what is dropped and merged)."""

    def rows():
        with Path(path).open(newline="") as fh:
            for rec in csv.DictReader(fh, delimiter=delimiter):
                sem = rec.get(sem_col) if sem_col else None
                yield rec[smiles_col], rec[value_col], (float(sem) if sem not in (None, "") else None)

    return make_labelset(rows())


def overlap(a: Sequence[str], b: Sequence[str]) -> list[str]:
    """The canonical SMILES present in both lists, sorted. Pretraining on molecules you then evaluate on is leakage."""
    ca = {canonical(s) for s in a} - {None}
    cb = {canonical(s) for s in b} - {None}
    return sorted(ca & cb)


def without(labels: LabelSet, smiles: Sequence[str]) -> LabelSet:
    """`labels` with the molecules in `smiles` removed (the leakage fix); the counts of what was lost are kept."""
    drop = {canonical(s) for s in smiles}
    keep = [i for i, s in enumerate(labels.smiles) if s not in drop]
    return LabelSet(
        [labels.smiles[i] for i in keep],
        [labels.y[i] for i in keep],
        [labels.sem[i] for i in keep],
        labels.n_unparseable,
        labels.n_nonfinite,
        labels.n_duplicates_merged,
    )
