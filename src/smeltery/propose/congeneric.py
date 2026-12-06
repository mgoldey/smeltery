"""Filter an enumerated candidate list to a congeneric pool: the analogues that share the parent's scaffold.

A surrogate on relative descriptors and fingerprints is only meaningful within a congeneric series -- the relative
descriptors are measured against the parent, and the paired-ΔΔE funnel pairs an analogue to the parent pose by pose,
which needs a common core. A molecule that merely passed enumeration (a ring contraction that changed the scaffold,
a bioisostere that replaced the pharmacophore) is not congeneric and does not belong in the pool the GP is fit on.

The test, cheapest first: same Bemis-Murcko scaffold as the parent (`shared_scaffold`), OR a maximum common
substructure covering at least `min_core_fraction` of the parent's heavy atoms (`mcs_core_fraction`). The parent
itself is always in the pool. The reason each molecule was kept or dropped is returned, because a pool that
silently drops candidates is indistinguishable from one that never had them -- the same discipline
`generate.enumerate` keeps.
"""

from __future__ import annotations

from dataclasses import dataclass, field

DEFAULT_MIN_CORE_FRACTION = 0.6


@dataclass
class CongenericReport:
    """Which candidates formed the pool and why the rest were dropped."""

    pool: list[str] = field(default_factory=list)  # canonical SMILES, parent first
    dropped: list[str] = field(default_factory=list)  # "<smiles>: <reason>"


def _canonical(smiles: str) -> str | None:
    from rdkit import Chem

    mol = Chem.MolFromSmiles(smiles)
    return None if mol is None else Chem.MolToSmiles(mol)


def _murcko(smiles: str) -> str | None:
    from rdkit import Chem
    from rdkit.Chem.Scaffolds import MurckoScaffold

    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        return None
    try:
        scaf = MurckoScaffold.GetScaffoldForMol(mol)
    except Exception:  # noqa: BLE001
        return None
    return Chem.MolToSmiles(scaf) if scaf is not None and scaf.GetNumAtoms() else None


def mcs_core_fraction(parent_smiles: str, smiles: str, timeout_s: int = 5) -> float:
    """Heavy-atom fraction of the PARENT covered by its maximum common substructure with `smiles` (0.0 on no match
    or a parse failure)."""
    from rdkit import Chem
    from rdkit.Chem import rdFMCS

    p = Chem.MolFromSmiles(parent_smiles)
    m = Chem.MolFromSmiles(smiles)
    if p is None or m is None or not p.GetNumHeavyAtoms():
        return 0.0
    res = rdFMCS.FindMCS(
        [p, m], timeout=timeout_s, matchValences=True, ringMatchesRingOnly=True, completeRingsOnly=True
    )
    if res.canceled or res.numAtoms == 0:
        return 0.0
    return res.numAtoms / p.GetNumHeavyAtoms()


def congeneric_pool(
    parent_smiles: str,
    candidates: list[str],
    *,
    min_core_fraction: float = DEFAULT_MIN_CORE_FRACTION,
    require_same_scaffold: bool = False,
) -> CongenericReport:
    """The congeneric subset of `candidates` (canonicalised, deduped, parent first). `require_same_scaffold` keeps
    only exact Murcko-scaffold matches; otherwise the MCS-fraction test also admits a molecule."""
    parent = _canonical(parent_smiles)
    if parent is None:
        raise ValueError(f"unparseable parent SMILES: {parent_smiles!r}")
    parent_scaffold = _murcko(parent)
    report = CongenericReport(pool=[parent])
    seen = {parent}
    for smi in candidates:
        canon = _canonical(smi)
        if canon is None:
            report.dropped.append(f"{smi}: unparseable")
            continue
        if canon in seen:
            continue
        seen.add(canon)
        scaffold = _murcko(canon)
        if parent_scaffold is not None and scaffold == parent_scaffold:
            report.pool.append(canon)
            continue
        if require_same_scaffold:
            report.dropped.append(f"{canon}: scaffold {scaffold!r} != parent {parent_scaffold!r}")
            continue
        frac = mcs_core_fraction(parent, canon)
        if frac >= min_core_fraction:
            report.pool.append(canon)
        else:
            report.dropped.append(f"{canon}: MCS covers {frac:.0%} of parent (< {min_core_fraction:.0%})")
    return report
