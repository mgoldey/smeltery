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
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class LabelSet:
    """Labels keyed by canonical SMILES AND solvent (the same dye in two solvents is two points): `smiles`, `y`, `sem`
    (None where there is none), `solvent` (a normalised `propose.solvent` name, None when not stated), and what was
    lost reading them. A row whose solvent is not in the solvent table cannot be featurised, so it is dropped and
    counted (`n_unknown_solvent`), its names kept in `unknown_solvents`: `solvent.register` them and read again."""

    smiles: list[str]
    y: list[float]
    sem: list[float | None]
    solvent: list[str | None] = field(default_factory=list)
    n_unparseable: int = 0
    n_nonfinite: int = 0
    n_duplicates_merged: int = 0
    n_unknown_solvent: int = 0
    unknown_solvents: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.solvent:
            object.__setattr__(self, "solvent", [None] * len(self.smiles))

    def __len__(self) -> int:
        return len(self.smiles)

    @property
    def sha256(self) -> str:
        """Content address of the labels (order-independent): `[smiles, y, sem, solvent]` rows, sorted."""
        rows = sorted(
            ([s, v, e, so] for s, v, e, so in zip(self.smiles, self.y, self.sem, self.solvent, strict=True)),
            key=json.dumps,
        )
        return hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest()


def canonical(smiles: str) -> str | None:
    from rdkit import Chem

    mol = Chem.MolFromSmiles(smiles)
    return None if mol is None else Chem.MolToSmiles(mol)


def make_labelset(rows: Iterable[tuple]) -> LabelSet:
    """Canonicalise `(smiles, value, sem[, solvent])` rows. Unparseable SMILES, non-finite values and solvents not in
    the solvent table are dropped and COUNTED. Repeats of the same molecule IN THE SAME SOLVENT are merged to their
    mean; the merged SEM is the standard error of the repeats when there are two or more (else the largest given
    SEM, and None when none was given). The same molecule in another solvent is another point."""
    from . import solvent as sv

    groups: dict[tuple[str, str | None], list[tuple[float, float | None]]] = {}
    bad_smiles = bad_value = bad_solvent = 0
    unknown: set[str] = set()
    for row in rows:
        smi, value, sem = row[0], row[1], row[2]
        sol = row[3] if len(row) > 3 else None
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
        if sol is not None and str(sol).strip() == "":
            sol = None
        if sol is not None:
            if not sv.is_known(sol):
                bad_solvent += 1
                unknown.add(str(sol))
                continue
            sol = sv.key(sol)
        s = None if sem is None or not math.isfinite(float(sem)) else float(sem)
        groups.setdefault((can, sol), []).append((v, s))
    smiles, y, sems, solvents, merged = [], [], [], [], 0
    for can, sol in sorted(groups, key=lambda k: (k[0], k[1] or "")):
        vals = groups[(can, sol)]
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
        solvents.append(sol)
    return LabelSet(smiles, y, sems, solvents, bad_smiles, bad_value, merged, bad_solvent, tuple(sorted(unknown)))


def load_labels(
    path: str | Path,
    *,
    smiles_col: str = "smiles",
    value_col: str,
    sem_col: str | None = None,
    solvent_col: str | None = None,
    delimiter: str = ",",
) -> LabelSet:
    """Read a delimited file with a header into a `LabelSet` (see `make_labelset` for what is dropped and merged)."""

    def rows():
        with Path(path).open(newline="") as fh:
            for rec in csv.DictReader(fh, delimiter=delimiter):
                sem = rec.get(sem_col) if sem_col else None
                sol = rec.get(solvent_col) if solvent_col else None
                yield rec[smiles_col], rec[value_col], (float(sem) if sem not in (None, "") else None), sol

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
        [labels.solvent[i] for i in keep],
        labels.n_unparseable,
        labels.n_nonfinite,
        labels.n_duplicates_merged,
        labels.n_unknown_solvent,
        labels.unknown_solvents,
    )
