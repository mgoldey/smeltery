"""Tiers: each one reads candidates and adds per-pose results.

A tier implements `run(candidates, ctx)` and `estimate_cost(candidates)`, and
declares what it writes: `produces()` maps each `Candidate.per_pose` key to its
unit, and `systematic_floor(quantity)` is the tier's own systematic error in that
unit, or None while unmeasured (the funnel then refuses to cut on it). It
reports in its native settings; nothing here hides a knob behind a "generic
energy" interface. Two tiers ship in the MWE:

* `PairedPoses`: builds the parent's pose ensemble and, for each analogue,
  pose i built on the parent's pose i, which is what makes ΔΔE pairable.
* `FieldInteraction`: ΔE_int = E(in field) − E(vacuum) at the same geometry,
  with ferric RHF. It is a difference, so it compares across formulas.

`Gfn2` (GFN2-xTB through the external `xtb` binary) is a GATE, not a ranker.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar, Protocol

import numpy as np
from rdkit import Chem
from rdkit.Chem import AllChem, rdFMCS
from rdkit.Chem.rdMolAlign import AlignMol

from .cost import (
    DftSize,
    available_memory_gb,
    dft_memory_gb,
    pbe_seconds_per_pose,
    rhf_calibration,
    sto3g_basis_functions,
    sto3g_basis_functions_strict,
)
from .gates import AtomOrderError, mol_for_pose, mol_with_h, require_passing_poses
from .model import ANGSTROM_TO_BOHR, HARTREE_TO_KCAL, KJ_PER_KCAL, NM_TO_ANGSTROM, Candidate, PointCharge, Pose


class NoCommonCoreError(RuntimeError):
    """Raised when the MCS gate refuses a pair instead of returning a degraded mapping."""


#: How far (Å) a mapped heavy atom of a GIVEN analogue pose may sit from the parent's pose 0. A sanity check against
#: a mis-mapped core (a flipped ring is over 1 Å off), not a test of exactness: the core is copied exactly afterwards.
GIVEN_POSE_CORE_TOL_ANG = 0.5


class Tier(Protocol):
    name: str
    #: The engines this tier drives, by name in `smeltery.engines.ENGINES`. A tuple, or a method where it depends on
    #: how the tier was built (a force field's backend, a docking provider). Their builds are part of the block's
    #: identity, so a result computed under one xtb is not served under another (`smeltery.reuse`).
    engines: ClassVar[tuple[str, ...]] = ()
    #: What the tier asks its engines for, from `smeltery.engines.TASKS`. A single point, a geometry optimization
    #: and a frequency are different tasks of one engine, not one tier with a hidden switch.
    task: ClassVar[str | None] = None

    #: Whether this tier's quantities are free energies, so that DIFFERENCES of them mean something. Required,
    #: and read as a refusal when absent (`smeltery.funnel.paired_delta`): a rank-only score that forgot to
    #: declare itself would otherwise be differenced as if it were a free energy, which is the whole defect.
    is_delta_g: bool

    def run(self, candidates: list[Candidate], ctx: dict) -> None: ...

    def estimate_cost(self, candidates: list[Candidate]) -> dict:
        """{quantity, unit, predicted, basis}; `predicted` is None when unmeasured, never a guess."""
        ...

    def settings(self) -> dict: ...

    def produces(self) -> dict[str, str]:
        """`Candidate.per_pose` keys this tier writes, mapped to their unit."""
        ...

    def systematic_floor(self, quantity: str) -> float | None:
        """Systematic error of `quantity` in its declared unit; None if unmeasured."""
        ...


class UndeclaredQuantityError(ValueError):
    """Raised when a tier writes a `per_pose` key it did not declare in `produces()`."""


@dataclass(frozen=True)
class MeasuredAt:
    """The settings a systematic floor was measured at. The floor holds for these settings and for no others.

    A floor is a measurement, not a property of the method's name: 0.825 kcal/mol measured for GFN2-xTB
    against DFT says nothing about a different functional or a different basis, and the tier pages say so in
    prose ("that 0.825 transfers to ... a different basis: it is one molecule, one conformer set"). This is
    that sentence as data, so a pipeline whose basis just changed gets None rather than somebody else's number.

    A field left None means the measurement had no such setting (xtb has no basis); it then matches only a tier
    that has no such setting either, because a floor measured without a basis cannot answer for one with it.
    """

    method: str
    functional: str | None = None
    basis: str | None = None
    source: str = ""

    def matches(self, settings: dict) -> bool:
        """Whether `settings` (a tier's own `settings()`) are the settings this floor was measured at."""
        for key in ("method", "functional", "basis"):
            want, got = getattr(self, key), settings.get(key)
            if want is None and got is None:
                continue
            if want is None or got is None or str(want).strip().lower() != str(got).strip().lower():
                return False
        return True


def floor_at_settings(tier: Tier, quantity: str, value: float) -> float | None:
    """`value` when `tier`'s current settings are the ones `quantity`'s floor was measured at, else None.

    A tier declares those settings in `floors_measured_at: {quantity: MeasuredAt}`. An undeclared quantity
    gives None: a floor nobody said where it came from is not a floor.
    """
    at = getattr(tier, "floors_measured_at", {}).get(quantity)
    return value if at is not None and at.matches(tier.settings()) else None


def run_checked(tier: Tier, candidates: list[Candidate], ctx: dict) -> None:
    """Run `tier`, then fail if it added or replaced a `per_pose` key it didn't declare."""
    before = {id(c): dict(c.per_pose) for c in candidates}
    tier.run(candidates, ctx)
    declared = set(tier.produces())
    for c in candidates:
        old = before[id(c)]
        written = {k for k, v in c.per_pose.items() if k not in old or old[k] is not v}
        undeclared = sorted(written - declared)
        if undeclared:
            raise UndeclaredQuantityError(
                f"tier {tier.name!r} wrote undeclared per_pose key(s) {undeclared} on "
                f"{c.name!r}; declared: {sorted(declared)}"
            )


def _unknown_quantity(tier: Tier, quantity: str) -> KeyError:
    return KeyError(f"tier {tier.name!r} does not produce {quantity!r}; produces {sorted(tier.produces())}")


_mol_with_h = mol_with_h  # `smeltery.gates.mol_with_h`, under the name this module's importers use


def _pose_from_conf(mol: Chem.Mol, conf_id: int) -> Pose:
    conf = mol.GetConformer(conf_id)
    xyz = np.array([list(conf.GetAtomPosition(i)) for i in range(mol.GetNumAtoms())])
    return Pose(tuple(a.GetSymbol() for a in mol.GetAtoms()), xyz)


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


def _core_is_structural(amol: Chem.Mol, pmol: Chem.Mol, heavy_mapping: list[tuple[int, int]]) -> bool:
    """True if `heavy_mapping` is injective, preserves elements, and maps every internal bond onto a bond.

    A necessary condition on any correspondence, and the cheap first screen. It is NOT sufficient:
    it cannot tell a correct mapping from a symmetry-equivalent relabelling, which is what the MCS
    cross-check in `_paired` decides.
    """
    d = {int(a): int(p) for a, p in heavy_mapping}
    if len(set(d.values())) != len(d):
        return False
    for a, p in d.items():
        if amol.GetAtomWithIdx(a).GetSymbol() != pmol.GetAtomWithIdx(p).GetSymbol():
            return False
    for b in amol.GetBonds():
        i, j = b.GetBeginAtomIdx(), b.GetEndAtomIdx()
        if i in d and j in d and pmol.GetBondBetweenAtoms(d[i], d[j]) is None:
            return False
    return True


def _loose_bond_params():
    params = Chem.AdjustQueryParameters.NoAdjustments()
    params.makeBondsGeneric = True
    return params


_LOOSE_BONDS = _loose_bond_params()


def _automorphisms(mol: Chem.Mol) -> list[dict[int, int]]:
    """Every symmetry of `mol`'s own graph, as atom -> atom maps.

    `GetSubstructMatches(self, uniquify=False)` enumerates the automorphism group: matching a molecule
    against itself without uniquifying returns one match per symmetry. Stereochemistry is stripped from
    a copy first, and bonds are compared loosely, so that groups which are chemically equivalent but
    written differently in a Kekule structure -- a carboxylate's two oxygens, one single-bonded and one
    double-bonded -- come out as the symmetry they are.
    """
    loose = Chem.Mol(mol)
    Chem.RemoveStereochemistry(loose)
    query = Chem.AdjustQueryProperties(loose, _LOOSE_BONDS)
    return [dict(enumerate(m)) for m in loose.GetSubstructMatches(query, uniquify=False, maxMatches=10000)]


def _agrees_with_any(
    known: list[tuple[int, int]], mcs_mappings: list[dict[int, int]], autos: list[dict[int, int]]
) -> bool:
    """True if `known` agrees with some MCS mapping after some automorphism of the parent.

    Agreement has to be modulo symmetry, not atom-for-atom. The two CH2 arms of a piperidine either
    side of its N are interchangeable, so the generator's index order and the MCS's pick differ on
    exactly those atoms while both are correct -- 11 of 130 real molecules did, always as the same
    pairwise swap. Comparing against the core's own matches is not enough: that swap is a symmetry of
    the whole PARENT, not of the extracted core, so the parent's automorphism group is what has to be
    quotiented out.
    """
    for mm in mcs_mappings:
        shared = [(a, p) for a, p in known if a in mm]
        if not shared:
            continue
        for auto in autos:
            if all(auto.get(mm[a], mm[a]) == p for a, p in shared):
                return True
    return False


def _extend_core_to_hydrogens(
    amol: Chem.Mol, pmol: Chem.Mol, heavy_mapping: list[tuple[int, int]]
) -> list[tuple[int, int]]:
    """Extend a heavy-atom core to its hydrogens by index order.

    `Chem.AddHs` preserves heavy-atom indices and appends hydrogens contiguously, so each mapped heavy
    atom's hydrogen neighbours pair in index order. An H-count mismatch leaves that pair's hydrogens
    unmapped rather than guessed; the heavy pair stays mapped.
    """
    mapping = list(heavy_mapping)
    for a_h, p_h in heavy_mapping:
        a_hs = sorted(n.GetIdx() for n in amol.GetAtomWithIdx(a_h).GetNeighbors() if n.GetAtomicNum() == 1)
        p_hs = sorted(n.GetIdx() for n in pmol.GetAtomWithIdx(p_h).GetNeighbors() if n.GetAtomicNum() == 1)
        for i in range(min(len(a_hs), len(p_hs))):
            mapping.append((a_hs[i], p_hs[i]))
    return mapping


def _rigid_jitter(xyz: np.ndarray, rng: np.random.Generator, max_deg: float, max_shift: float) -> np.ndarray:
    """Rotate about the centroid by a random axis/angle and translate."""
    axis = rng.normal(size=3)
    axis /= np.linalg.norm(axis)
    theta = np.deg2rad(rng.uniform(-max_deg, max_deg))
    k = np.array([[0, -axis[2], axis[1]], [axis[2], 0, -axis[0]], [-axis[1], axis[0], 0]])
    rot = np.eye(3) + np.sin(theta) * k + (1 - np.cos(theta)) * (k @ k)
    c = xyz.mean(axis=0)
    return (xyz - c) @ rot.T + c + rng.uniform(-max_shift, max_shift, size=3)


@dataclass
class PairedPoses:
    """Pose ensemble for the parent, plus paired poses for each analogue.

    Parent: `n_poses` ETKDG conformers, aligned onto conformer 0, each given
    a seeded rigid jitter to mimic the spread of docked poses. With
    `parent_poses_given=True` the parent's existing `poses` (for example from
    `Docking`) are used as they are, unjittered: `n_poses`, `jitter_deg` and
    `jitter_ang` then play no part, and the pose count is `len(parent.poses)`.

    Analogue pose i: every atom the maximum common substructure maps onto
    the parent (hydrogens included) is COPIED EXACTLY from parent pose i.
    Only unmapped atoms (the substituent) come from a fresh embedding that
    has been aligned onto the mapped core. Pairing an analogue with ITSELF
    therefore maps every atom, copies every coordinate, and gives a
    per-pose ΔΔE of exactly 0.0. That is the self-pair anchor.

    The copied core and the freshly embedded substituent meet at a junction whose
    bond lengths and angles are not those of any force field, and PoseBusters
    rejects such poses (measured on docked and on ETKDG parents alike: bond_lengths,
    bond_angles, internal_energy). `relax_unmapped=True` relaxes ONLY the unmapped
    atoms with MMFF94, the mapped atoms held fixed, so every mapped coordinate is
    still an exact copy of the parent's; the pose is refused (RuntimeError) if MMFF
    cannot type the molecule or does not converge. Off by default: it changes the
    substituent's geometry and hence the ΔΔE.

    With `analogue_poses_given=True`, an analogue that already carries poses keeps its FIRST pose as pose 0 of the
    pair (a generator's geometry for the new atoms). Every mapped atom of that pose is still overwritten with the
    parent's pose-0 coordinate, so the core remains an exact copy and the self-pair anchor holds; the pose is refused
    (ValueError) if its atom order is not that of the SMILES with hydrogens added, or a mapped heavy atom sits more
    than `GIVEN_POSE_CORE_TOL_ANG` from the parent's pose 0. Poses 1..n-1 are built as above, and a given pose is
    never relaxed, whatever `relax_unmapped` says.

    The MCS gate REFUSES rather than degrades: a pair with no common core, a
    core below `min_core_heavy` heavy atoms, a search that hit its timeout, or
    a molecule paired with an identical one whose core misses atoms, raises
    `NoCommonCoreError`. A partial mapping would leave most atoms to a free
    re-embedding, which is a different quantity from a paired difference (a
    campaign saw self-MCS collapse to 19 of 41 atoms on poses whose bonds were
    perceived from coordinates). Topology here always comes from SMILES.
    """

    #: Builds poses and writes no per_pose quantity, so there is nothing here to difference.
    is_delta_g = False

    n_poses: int = 6
    seed: int = 20261005
    jitter_deg: float = 15.0
    jitter_ang: float = 0.5
    min_core_heavy: int = 3
    mcs_timeout_s: int = 10
    parent_poses_given: bool = False
    relax_unmapped: bool = False
    analogue_poses_given: bool = False
    #: Index of the first pose in the ensemble it was cut from: analogue pose i embeds its unmapped atoms with seed
    #: `seed + first_pose_index + i`, so poses kept after dropping leading ones are the poses they were before the drop.
    first_pose_index: int = 0
    #: Known scaffold cores: analogue name -> list of (analogue HEAVY atom, parent HEAVY atom) pairs.
    #: Supplied by a caller that knows the correspondence by construction (`ScaffoldGrowth` pins the
    #: scaffold, measured at 0.045-0.059 A RMSD with every element symbol and all 43/43 internal bonds
    #: preserved). A named core skips the MCS SEARCH but not its check: it is validated against a
    #: heavy-atom MCS, up to graph automorphism, and a conflict refuses. Hydrogens are added by
    #: `_extend_core_to_hydrogens`, so pass heavy atoms only.
    known_cores: dict[str, list[tuple[int, int]]] | None = field(default=None, repr=False, compare=False)
    name: str = "paired_poses"
    engines: ClassVar[tuple[str, ...]] = ("rdkit",)
    task: ClassVar[str] = "conformer_search"
    #: Per analogue name: (analogue atom, parent atom) pairs copied exactly. Read
    #: by `smeltery.generate.pairs_from_candidates`; reset on every `run`. OUTPUT ONLY:
    #: a known core goes in through `known_cores`, never through this field.
    scaffold_maps: dict[str, list[tuple[int, int]]] = field(default_factory=dict, repr=False, compare=False)
    #: Names whose known core could not be cross-checked because the MCS found no core at all.
    #: Not observed on 130 generated molecules; a caller that cares should treat these as suspect.
    unvalidated_cores: set[str] = field(default_factory=set, repr=False, compare=False)

    def settings(self) -> dict:
        return {
            k: getattr(self, k)
            for k in (
                "n_poses",
                "seed",
                "jitter_deg",
                "jitter_ang",
                "min_core_heavy",
                "mcs_timeout_s",
                "parent_poses_given",
                "relax_unmapped",
                "analogue_poses_given",
            )
        } | ({"first_pose_index": self.first_pose_index} if self.first_pose_index else {})  # 0: digests unchanged

    def produces(self) -> dict[str, str]:
        return {}  # writes poses, no per_pose quantity

    def systematic_floor(self, quantity: str) -> float | None:
        raise _unknown_quantity(self, quantity)

    def estimate_cost(self, candidates: list[Candidate]) -> dict:
        return {
            "quantity": "wall_time",
            "unit": "s",
            "predicted": None,
            "basis": f"unmeasured: no recorded timing for {len(candidates) * self.n_poses} RDKit embeddings",
        }

    def run(self, candidates: list[Candidate], ctx: dict) -> None:
        parent = ctx["parent"]
        pmol = _mol_with_h(parent.smiles)
        psym = tuple(a.GetSymbol() for a in pmol.GetAtoms())
        if self.parent_poses_given:
            if not parent.poses:
                raise ValueError(f"{parent.name}: parent_poses_given is set but the parent has no poses")
            for i, pose in enumerate(parent.poses):
                if tuple(pose.symbols) != psym:
                    raise ValueError(f"{parent.name} pose {i}: atom order does not match the SMILES (with H added)")
            parent_poses = [np.array(p.coords_ang, dtype=float) for p in parent.poses]
        else:
            cids = list(AllChem.EmbedMultipleConfs(pmol, numConfs=self.n_poses, randomSeed=self.seed))
            if len(cids) < self.n_poses:
                raise RuntimeError(f"{parent.name}: embedded only {len(cids)} of {self.n_poses} poses")
            AllChem.MMFFOptimizeMoleculeConfs(pmol)
            rng = np.random.default_rng(self.seed)
            parent_poses: list[np.ndarray] = []
            for cid in cids:
                AlignMol(pmol, pmol, prbCid=cid, refCid=cids[0])
                xyz = _pose_from_conf(pmol, cid).coords_ang
                parent_poses.append(
                    xyz if cid == cids[0] else _rigid_jitter(xyz, rng, self.jitter_deg, self.jitter_ang)
                )
            parent.poses = [Pose(psym, x) for x in parent_poses]
        # Known cores come from exactly one place: the `known_cores` field, or `ctx["known_cores"]` for
        # a caller that builds them per run. `scaffold_maps` is this tier's OUTPUT and is never read as
        # input -- doing so would feed one run's results back into the next as trusted mappings.
        provided: dict[str, list[tuple[int, int]]] = {}
        for src in (self.known_cores, ctx.get("known_cores")):
            if isinstance(src, dict):
                provided.update(src)

        # Reset the published maps and the unvalidated-core set; both are per-run.
        self.scaffold_maps = {}
        self.unvalidated_cores = set()

        for cand in candidates:
            if cand is parent:
                continue
            override = provided.get(cand.name)
            cand.poses = self._paired(pmol, parent_poses, cand, override, override is not None)

    def _paired(
        self,
        pmol: Chem.Mol,
        parent_poses: list[np.ndarray],
        cand: Candidate,
        provided_mapping=None,
        validate_known_core: bool = False,
    ) -> list[Pose]:
        amol = _mol_with_h(cand.smiles)
        if provided_mapping is not None:
            heavy_mapping = [(int(a), int(p)) for a, p in provided_mapping]
            if not heavy_mapping:
                raise NoCommonCoreError(f"{cand.name}: the provided scaffold mapping is empty")
            # Cross-validate a known core against a heavy-atom MCS (cheap: median 0.00 s, mean 2.15 s
            # over 130 generated molecules, and a usable core was found for all 130).
            self.unvalidated_cores.discard(cand.name)
            if validate_known_core:
                known_heavy = list(heavy_mapping)
                pmol_h, amol_h = Chem.RemoveHs(pmol), Chem.RemoveHs(amol)
                if not _core_is_structural(amol_h, pmol_h, known_heavy):
                    raise NoCommonCoreError(
                        f"{cand.name}: the provided scaffold mapping is not a structural correspondence "
                        f"(injective, element- and bond-preserving): {known_heavy[:5]}..."
                    )
                mcs = rdFMCS.FindMCS(
                    [pmol_h, amol_h],
                    atomCompare=rdFMCS.AtomCompare.CompareElements,
                    bondCompare=rdFMCS.BondCompare.CompareOrder,
                    ringMatchesRingOnly=True,
                    completeRingsOnly=True,
                    timeout=self.mcs_timeout_s,
                )
                # A cancelled search still validates: cancellation bounds the PROOF of maximality, not
                # the correctness of the core it already found.
                core = Chem.MolFromSmarts(mcs.smartsString) if mcs.smartsString else None
                p_match = pmol_h.GetSubstructMatch(core) if core is not None else ()
                matches = amol_h.GetSubstructMatches(core, uniquify=False) if core is not None else ()
                if p_match and matches:
                    mcs_mappings = [dict(zip(m, p_match, strict=True)) for m in matches]
                    if not _agrees_with_any(known_heavy, mcs_mappings, _automorphisms(pmol_h)):
                        shared = [(a, p, mcs_mappings[0][a]) for a, p in known_heavy if a in mcs_mappings[0]]
                        raise NoCommonCoreError(
                            f"{cand.name}: the provided scaffold mapping conflicts with the MCS core on "
                            f"{sum(1 for _, p, m in shared if p != m)} of {len(shared)} shared atoms and with "
                            f"none of the {len(mcs_mappings)} symmetry-equivalent matches; "
                            f"(analogue, provided, mcs) e.g. {[t for t in shared if t[1] != t[2]][:4]}"
                        )
                else:
                    # Not seen in 130 molecules; the mapping is used but flagged, never silently trusted.
                    self.unvalidated_cores.add(cand.name)
            # Extend the heavy-atom core to hydrogens (mechanical, index order).
            mapping = _extend_core_to_hydrogens(amol, pmol, heavy_mapping)
            if not mapping:
                raise NoCommonCoreError(f"{cand.name}: the provided scaffold mapping is empty")
            for a, p in mapping:
                if a < 0 or a >= amol.GetNumAtoms() or p < 0 or p >= pmol.GetNumAtoms():
                    raise NoCommonCoreError(f"{cand.name}: scaffold mapping index out of range")
                if amol.GetAtomWithIdx(a).GetSymbol() != pmol.GetAtomWithIdx(p).GetSymbol():
                    raise NoCommonCoreError(f"{cand.name}: scaffold mapping pairs atoms of different elements")
        else:
            # Search HEAVY-ATOM graphs, then extend the core to hydrogens, exactly as the known-core
            # branch above does. The exact MCS is exponential in graph size, so the explicit hydrogens
            # roughly double the node count and make drug-sized pairs intractable: PLB cdk8 lig_39 vs
            # lig_30 (30 heavy atoms each) solves in ~5 s heavy-only and does not finish in 8 minutes
            # with H, so every plausible mcs_timeout_s refused a pair whose core is found in seconds
            # (issue #161). The core is the same core either way; only the search cost changes.
            pmol_h, amol_h = Chem.RemoveHs(pmol), Chem.RemoveHs(amol)
            mcs = rdFMCS.FindMCS(
                [pmol_h, amol_h],
                atomCompare=rdFMCS.AtomCompare.CompareElements,
                bondCompare=rdFMCS.BondCompare.CompareOrder,
                ringMatchesRingOnly=True,
                completeRingsOnly=True,
                timeout=self.mcs_timeout_s,
            )
            if mcs.canceled:
                raise NoCommonCoreError(
                    f"{cand.name}: MCS search timed out after mcs_timeout_s={self.mcs_timeout_s} s; "
                    "an unfinished core is not a core. Raise PairedPoses(mcs_timeout_s=...): "
                    "the exact search on drug-sized molecules can take tens of seconds."
                )
            core = Chem.MolFromSmarts(mcs.smartsString) if mcs.smartsString else None
            p_idx = pmol_h.GetSubstructMatch(core) if core is not None else ()
            a_idx = amol_h.GetSubstructMatch(core) if core is not None else ()
            if not p_idx or not a_idx:
                raise NoCommonCoreError(f"{cand.name}: no common core with the parent")
            # `Chem.RemoveHs` preserves heavy-atom indices, so these indices are already the
            # H-bearing molecules' heavy-atom indices and need no translation.
            heavy_mapping = list(zip(a_idx, p_idx, strict=True))  # (analogue heavy atom, parent heavy atom)
            mapping = _extend_core_to_hydrogens(amol, pmol, heavy_mapping)
            if (
                Chem.MolToSmiles(Chem.RemoveHs(amol)) == Chem.MolToSmiles(Chem.RemoveHs(pmol))
                and len(mapping) != amol.GetNumAtoms()
            ):
                raise NoCommonCoreError(
                    f"{cand.name}: identical to the parent but the core maps {len(mapping)} of "
                    f"{amol.GetNumAtoms()} atoms; refusing a degraded self-mapping"
                )
        # One gate for both routes: a core too small to pair on is refused whether it was searched
        # for or supplied.
        n_heavy = sum(1 for a, _ in mapping if amol.GetAtomWithIdx(a).GetAtomicNum() > 1)
        if n_heavy < self.min_core_heavy:
            raise NoCommonCoreError(
                f"{cand.name}: common core has {n_heavy} heavy atom(s), fewer than "
                f"min_core_heavy={self.min_core_heavy}; refusing a degraded mapping"
            )
        self.scaffold_maps[cand.name] = mapping
        sym = tuple(a.GetSymbol() for a in amol.GetAtoms())
        given = cand.poses[0] if self.analogue_poses_given and cand.poses else None
        if given is not None:
            self._check_given_pose(cand, given, amol, sym, mapping, parent_poses[0])
        poses = []
        for i, pxyz in enumerate(parent_poses):
            if i == 0 and given is not None:
                xyz = np.array(given.coords_ang, dtype=float)
                for a, p in mapping:  # exact copy of every mapped atom, as in the default path
                    xyz[a] = pxyz[p]
                poses.append(Pose(sym, xyz))
                continue
            if len(mapping) == amol.GetNumAtoms():
                xyz = np.zeros((amol.GetNumAtoms(), 3))
            else:
                cid = AllChem.EmbedMolecule(amol, randomSeed=self.seed + self.first_pose_index + i)
                if cid < 0:
                    raise RuntimeError(f"{cand.name}: could not embed pose {i}")
                ref = Chem.Mol(pmol)
                ref.RemoveAllConformers()
                conf = Chem.Conformer(pmol.GetNumAtoms())
                for j, (x, y, z) in enumerate(pxyz):
                    conf.SetAtomPosition(j, (float(x), float(y), float(z)))
                ref.AddConformer(conf, assignId=True)
                AlignMol(amol, ref, atomMap=mapping)
                xyz = _pose_from_conf(amol, 0).coords_ang.copy()
            for a, p in mapping:  # exact copy of every mapped atom
                xyz[a] = pxyz[p]
            if self.relax_unmapped and len(mapping) < amol.GetNumAtoms():
                xyz = self._relax_unmapped(amol, xyz, [a for a, _ in mapping], f"{cand.name} pose {i}")
            poses.append(Pose(sym, xyz))
        return poses

    def _check_given_pose(
        self,
        cand: Candidate,
        given: Pose,
        amol: Chem.Mol,
        sym: tuple[str, ...],
        mapping: list[tuple[int, int]],
        parent_pose0: np.ndarray,
    ) -> None:
        if tuple(given.symbols) != sym:
            raise ValueError(f"{cand.name}: the given pose's atom order does not match the SMILES (with H added)")
        heavy = [(a, p) for a, p in mapping if amol.GetAtomWithIdx(a).GetAtomicNum() > 1]
        if not heavy:
            raise ValueError(f"{cand.name}: the common core has no heavy atom, so a given pose cannot be checked")
        worst = float(np.max([np.linalg.norm(given.coords_ang[a] - parent_pose0[p]) for a, p in heavy]))
        if not np.isfinite(worst) or worst > GIVEN_POSE_CORE_TOL_ANG:
            raise ValueError(
                f"{cand.name}: a core atom of the given pose sits {worst:.2f} A from the parent's pose 0 "
                f"(limit {GIVEN_POSE_CORE_TOL_ANG} A); the pose is not on the parent's core"
            )

    def _relax_unmapped(self, amol: Chem.Mol, xyz: np.ndarray, mapped: list[int], label: str) -> np.ndarray:
        """MMFF94 minimization with every mapped atom fixed: only the substituent moves."""
        from rdkit.Chem import rdForceFieldHelpers as ffh

        mol = Chem.Mol(amol)
        conf = Chem.Conformer(mol.GetNumAtoms())
        for k, (x, y, z) in enumerate(xyz):
            conf.SetAtomPosition(k, (float(x), float(y), float(z)))
        mol.RemoveAllConformers()
        mol.AddConformer(conf, assignId=True)
        props = ffh.MMFFGetMoleculeProperties(mol)
        if props is None:
            raise RuntimeError(f"{label}: MMFF94 cannot type this molecule, so the substituent cannot be relaxed")
        ff = ffh.MMFFGetMoleculeForceField(mol, props)
        for a in mapped:
            ff.AddFixedPoint(a)
        if ff.Minimize(maxIts=5000) != 0:
            raise RuntimeError(f"{label}: the constrained MMFF94 relaxation did not converge")
        out = np.array(mol.GetConformer().GetPositions(), dtype=float)
        out[mapped] = xyz[mapped]  # the fixed atoms did not move; this makes "exact copy" hold bit for bit
        return out


def _density_of(res):
    """A converged SCF's total AO density, for `run_rhf(dm0=...)`, or None when there is none to give.

    None, not an error, in three ordinary cases: the leg was REPLAYED from the checkpoint (a logged SCF
    line carries an energy, not a matrix); this ferric is older than `dm0` and its result has no
    `density()`; or the leg did not converge, whose density is not a solution to start another SCF from.
    The caller then starts that SCF cold, which is correct, only slower.
    """
    if not getattr(res, "converged", False):
        return None
    get = getattr(res, "density", None)
    if not callable(get):
        return None
    try:
        return get()
    except Exception:  # a result object that has the name but cannot produce it: start cold, never fail the run
        return None


def _replayed(row: dict) -> SimpleNamespace:
    """A checkpointed SCF line (`_calc_entry`) as the engine result it was logged from."""
    return SimpleNamespace(
        converged=bool(row["converged"]), iterations=int(row["iterations"]), energy=float(row["energy_hartree"])
    )


class _NotConverged:
    """An engine result the ladder refused: `converged` is False whatever the engine said; the rest is the engine's."""

    def __init__(self, res) -> None:
        self._res = res

    converged = False

    def __getattr__(self, name: str):
        return getattr(self._res, name)


def _calc_entry(candidate: str, pose: int, leg: str, result, energy: float, seconds: float) -> dict:
    """One `calc_log` line: a single SCF, logged whether or not it converged."""
    return {
        "candidate": candidate,
        "pose": pose,
        "leg": leg,
        "converged": bool(result.converged),
        "iterations": int(result.iterations),
        "energy_hartree": float(energy),
        "seconds": float(seconds),
    }


calc_entry = _calc_entry  # the public name, for the Temporal activity that logs an SCF the same way


def pose_label(candidate: str, pose: int) -> str:
    """The xyz comment line of one pose's molecule: what the engine (and a fake engine's rules) see."""
    return f"{candidate} pose {pose}"


def ferric_molecule(ferric, pose: Pose, label: str, charge: int):
    """The engine's molecule of one pose at the SMILES' net charge."""
    return ferric.Molecule.from_xyz_string(pose.to_xyz(label), charge=charge)


def ferric_charges(field) -> list:
    """The field's point charges as the engine takes them (Bohr: `PointCharge.as_ferric_bohr`)."""
    return [c.as_ferric_bohr() for c in field]


def _field_context(tier, ferric, ctx: dict) -> tuple[list, Any, Any]:
    """A field tier's per-run setup: record the field's provenance on `tier`, and return (the engine's point
    charges, the engine's basis set, the plain run's SCF checkpoint or None)."""
    field: list[PointCharge] = ctx["field"]
    tier.field_provenance = getattr(field, "provenance", None)
    return ferric_charges(field), ferric.BasisSet.bundled(tier.basis), ctx.get("checkpoint")


def interaction_kcal(vac_hartree: float, fld_hartree: float) -> float:
    """dE_int of one pose, kcal/mol: the field leg's energy minus the vacuum leg's (Hartree), converted."""
    return (fld_hartree - vac_hartree) * HARTREE_TO_KCAL


def _scf_kwargs(energy_conv: float, density_conv: float, max_iter: int | None) -> dict:
    """The SCF keyword arguments every field tier passes: the thresholds, and `max_iter` only when set."""
    kw: dict = {"energy_conv": energy_conv, "density_conv": density_conv}
    if max_iter is not None:
        kw["max_iter"] = max_iter
    return kw


def _unmeasured_cost(why: str) -> dict:
    """`estimate_cost` when there is no measured model for the case: wall time, predicted None, and why."""
    return {"quantity": "wall_time", "unit": "s", "predicted": None, "basis": f"unmeasured: {why}"}


#: How far (Hartree) a rung's "converged" energy may sit above the lowest energy an earlier rung of the same leg
#: reached before the convergence is refused. Every SCF iterate is the energy of a real determinant, so the RHF
#: minimum cannot lie above one already reached; a rung that stops there has settled on a wrong state (ferric before
#: 455b8fbad: ADIIS with a level shift "converged" in 3 iterations, 0.8 Ha high). 1e-4 Ha is 0.06 kcal/mol.
FALSE_CONVERGENCE_HARTREE = 1e-4


def refuse_false_convergence(row: dict, earlier: list[dict]) -> dict:
    """`row` (a `calc_log` line) as the ladder must treat it: a converged line whose energy lies more than
    `FALSE_CONVERGENCE_HARTREE` above the lowest energy of `earlier` (the same leg's lines at lower rungs) becomes
    not converged, keeping what the engine said under `engine_converged` and why under `refused`."""
    if not row.get("converged"):
        return row
    lows = [float(r["energy_hartree"]) for r in earlier if r.get("energy_hartree") is not None]
    if not lows or float(row["energy_hartree"]) <= min(lows) + FALSE_CONVERGENCE_HARTREE:
        return row
    low = min(lows)
    return {
        **row,
        "converged": False,
        "engine_converged": True,
        "refused": f"false convergence: {float(row['energy_hartree']):.6f} Ha is "
        f"{float(row['energy_hartree']) - low:.4f} Ha above {low:.6f} Ha, which an earlier rung of this leg reached",
    }


#: `run_rhf` knobs a remedy rung may override, with their types: they change how the SCF reaches its solution, not
#: which solution it reports.
REMEDY_KEYS: dict[str, type] = {
    "max_iter": int,
    "diis": str,
    "diis_size": int,
    "level_shift": float,
    "soscf": bool,
    "guess": str,
}
#: The DIIS flavours ferric's `run_rhf(diis=...)` accepts (a string; True is a TypeError there).
DIIS_KINDS = ("pulay", "adiis", "ediis")
#: The initial guesses ferric's `run_rhf(guess=...)` accepts for a rung ("sad" is its alias of "minao", so it adds
#: nothing). A different guess changes where the SCF starts, not which solution it reports; a rung that lands on
#: another state is caught by `refuse_false_convergence`, which compares the energies of the leg's rungs.
GUESS_KINDS = ("minao", "hcore")
#: What `FieldInteraction.guess_from` accepts. "off" is the historical behaviour: every SCF starts from
#: ferric's own guess. The others pass a converged density as `run_rhf(dm0=...)`, which needs a ferric
#: that takes it (after rc12; `dm0` and `guess`/`guess_basis` are mutually exclusive there).
#: `"pose"` is accepted by the config but refused before any SCF runs: see `FieldInteraction.__post_init__`.
GUESS_FROM = ("off", "leg", "pose")
#: The string-valued knobs and the values each takes.
REMEDY_CHOICES: dict[str, tuple[str, ...]] = {"diis": DIIS_KINDS, "guess": GUESS_KINDS}
#: The longest ladder (remedy rungs after rung 0). A failed SCF of this system costs hours of CPU (docs/benchmarks/
#: danuglipron_halogen.md: 5,000 to 7,500 CPU-s each), so a ladder is bounded and a pose is never retried endlessly.
MAX_REMEDY_RUNGS = 5
#: What `FieldInteraction(on_scf_failure=...)` takes: "raise" stops the tier on a pose that fails every rung (the
#: default, and the behaviour before the option); "drop" records that pose's failure and goes on.
ON_SCF_FAILURE = ("raise", "drop")
#: A deterministic escalation ladder for a pose that does not converge, built only from knobs ferric's `run_rhf`
#: takes (`ferric.run_rhf.__doc__`, 0.1.0rc10): more iterations, then ADIIS with a level shift, then a different
#: initial guess with a larger shift and second-order steps. ferric has no damping option. No rung touches a
#: threshold or the occupations (`REMEDY_REFUSED`). Opt in: `remedies = DEFAULT_SCF_LADDER`.
DEFAULT_SCF_LADDER: tuple[dict, ...] = (
    {"max_iter": 400},
    {"diis": "adiis", "level_shift": 0.5, "max_iter": 400},
    {"diis": "adiis", "guess": "hcore", "level_shift": 1.0, "soscf": True, "max_iter": 400},
)
#: Knobs a remedy may NOT override, and why: each changes the quantity being measured, so a value from that rung
#: would not be the same measurement as a value from rung 0.
REMEDY_REFUSED: dict[str, str] = {
    "energy_conv": "a looser energy threshold changes the precision of the reported energy",
    "density_conv": "a looser density threshold changes the precision of the reported energy",
    "smearing": "fractional occupations change the state whose energy is reported",
}


def check_remedies(remedies) -> list[dict]:
    """The remedy ladder as a list of plain dicts, or ValueError naming the first bad rung.

    Rung 0 is the tier's own settings; rung k (k >= 1) is rung 0 with `remedies[k - 1]` applied on top."""
    if not isinstance(remedies, (list, tuple)):
        raise ValueError("remedies must be a list of tables of run_rhf knob overrides")
    if len(remedies) > MAX_REMEDY_RUNGS:
        raise ValueError(
            f"remedies has {len(remedies)} rungs; at most {MAX_REMEDY_RUNGS} (a failing SCF costs hours, so the "
            "ladder is bounded)"
        )
    out = []
    for k, r in enumerate(remedies, start=1):
        if not isinstance(r, dict) or not r:
            raise ValueError(f"remedies rung {k} must be a non-empty table of run_rhf knob overrides")
        for key, v in r.items():
            if key in REMEDY_REFUSED:
                raise ValueError(
                    f"remedies rung {k} overrides {key!r}: {REMEDY_REFUSED[key]}, so a value from that rung would "
                    f"not be the same quantity; allowed overrides: {sorted(REMEDY_KEYS)}"
                )
            if key not in REMEDY_KEYS:
                raise ValueError(f"remedies rung {k}: unknown override {key!r}; allowed: {sorted(REMEDY_KEYS)}")
            want = REMEDY_KEYS[key]
            if want is str:
                if v not in REMEDY_CHOICES[key]:
                    raise ValueError(f"remedies rung {k}: {key} = {v!r} is not one of {list(REMEDY_CHOICES[key])}")
                continue
            ok = isinstance(v, bool) if want is bool else (isinstance(v, (int, float)) and not isinstance(v, bool))
            if want is int and ok:
                ok = isinstance(v, int) and v >= 1
            if want is float and ok:
                ok = v >= 0
            if not ok:
                raise ValueError(f"remedies rung {k}: {key} = {v!r} is not a valid {want.__name__}")
        out.append({key: (float(v) if REMEDY_KEYS[key] is float else v) for key, v in r.items()})
    return out


@dataclass
class FieldInteraction:
    """ΔE_int = E_RHF(in point-charge field) − E_RHF(vacuum), per pose, in kcal/mol.

    Both energies are at the same geometry, so the difference is the field's
    interaction energy including the electronic polarization it induces. Unlike
    a total energy, it is comparable between molecules of different formula.

    `remedies` is a ladder for a non-converged SCF: each rung a dict of `run_rhf` overrides (`REMEDY_KEYS`), tried
    in order when the SCF before it did not converge (`result.converged`). Each leg (vacuum, field) of a pose climbs
    on its own; the pose's value records the higher of its two legs' rungs in `per_pose["scf_rung"]`, and each SCF
    its own rung in the calc log. Empty (the default) is exactly the tier without a ladder: same settings, same
    record. The ladder is bounded (`MAX_REMEDY_RUNGS`) and deterministic: a leg is tried once per rung, never again.

    `on_scf_failure` says what a pose that fails every rung does. "raise" (the default) stops the tier with a
    RuntimeError, as before. "drop" records the failure in `failures` (candidate, pose, leg, reason, rungs tried),
    puts NaN at that pose in `per_pose["dE_int"]` (and `scf_rung`), skips the field leg of a pose whose vacuum leg
    failed (it would not be reported), and goes on; `planning.run_plan` then pairs over the poses that converged for
    both the analogue and the parent, and records what was dropped and why. A failure is never silent.
    """

    #: dE_int is already a difference at one geometry, which is what makes paired ddE meaningful.
    is_delta_g = True

    basis: str = "sto-3g"
    energy_conv: float = 1e-10
    density_conv: float = 1e-8
    max_iter: int | None = None  # None leaves ferric's default; a value is passed to both SCFs of every pose
    remedies: list[dict] = field(default_factory=list)
    on_scf_failure: str = "raise"
    #: Reuse a converged density as the next SCF's starting guess (`run_rhf(dm0=...)`), instead of
    #: re-guessing from MINAO. Off by default: it needs a ferric with `dm0` (after rc12) and it changes
    #: how many iterations each SCF takes, so a run states it. Two reuses, both at FIXED atoms:
    #:   "leg"  the field leg starts from the vacuum leg's density -- SAME geometry, same AOs, only the
    #:          one-electron potential differs. The cheapest and safest reuse.
    #:   "pose" additionally, each pose's vacuum leg starts from the previous pose's. Sound only because
    #:          `[given_poses]` poses are RIGID motions of one conformer: ferric's warm_start notes the
    #:          occupied metric M = 1 exactly under rigid translation/rotation and leaves 1 only as the
    #:          molecule DEFORMS. Do NOT use it where poses differ by more than a rigid motion.
    #: A carried guess follows the previous SCF's STATE: where a cold guess would find a different,
    #: lower solution, reuse keeps the old one. `refuse_false_convergence` still compares rungs.
    guess_from: str = "off"
    name: str = "field_interaction"
    engines: ClassVar[tuple[str, ...]] = ("ferric",)
    task: ClassVar[str] = "single_point"
    field_provenance: dict | None = None  # set from a `PocketField` in `run`: file digest, pdb2pqr30 version, cutoff
    #: One dict per SCF of the last `run` (candidate, pose, leg, converged, iterations, energy_hartree, seconds).
    calc_log: list[dict] = field(default_factory=list, init=False, repr=False, compare=False)
    #: One dict per pose leg that failed every rung in the last `run` ("drop" only): candidate, pose, leg, outcome,
    #: reason, rungs_tried.
    failures: list[dict] = field(default_factory=list, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        self.remedies = check_remedies(self.remedies)
        if self.on_scf_failure not in ON_SCF_FAILURE:
            raise ValueError(f"on_scf_failure = {self.on_scf_failure!r} is not one of {list(ON_SCF_FAILURE)}")
        if self.guess_from not in GUESS_FROM:
            raise ValueError(f"guess_from = {self.guess_from!r} is not one of {list(GUESS_FROM)}")
        if self.guess_from == "pose":
            # Refused here rather than part-way through a long run. A pose is a rigid motion, so the AO basis
            # moves with the atoms and the carried density is not idempotent in the new overlap: ferric checks
            # tr(D S) against the electron count and raises (measured: 9.93 of 10 on a 20 degree rotation,
            # 63.42 of 64 on a 15 degree one). Carrying orbitals across geometries needs the Löwdin
            # re-orthonormalization in ferric's `warm_start`, which `run_rhf(dm0=...)` does not do.
            raise ValueError(
                "guess_from = 'pose' cannot work through run_rhf(dm0=...): a pose is a rigid motion, so the "
                "carried density is not idempotent in the moved basis and ferric refuses it on the electron "
                "count. Use 'leg' (the field leg from the vacuum leg at the same geometry), or 'off'."
            )

    def settings(self) -> dict:
        s = {
            "method": "RHF",
            "basis": self.basis,
            "energy_conv": self.energy_conv,
            "density_conv": self.density_conv,
            "max_iter": self.max_iter,
            "engine": "ferric",
            "field": self.field_provenance,
        }
        if self.remedies:  # only when set, so configs without a ladder keep their digests
            s["remedies"] = [dict(r) for r in self.remedies]
        if self.on_scf_failure != "raise":  # likewise: the numbers do not change, what a failure does does
            s["on_scf_failure"] = self.on_scf_failure
        if self.guess_from != "off":  # a starting guess is a run decision: recorded, and in the digest
            s["guess_from"] = self.guess_from
        return s

    def produces(self) -> dict[str, str]:
        if self.remedies:
            return {"dE_int": "kcal/mol", "scf_rung": "rung"}
        return {"dE_int": "kcal/mol"}

    def systematic_floor(self, quantity: str) -> float | None:
        if quantity not in self.produces():
            raise _unknown_quantity(self, quantity)
        return None  # dE_int: charge-model / basis sensitivity not yet measured; scf_rung is a count, not ranked

    def estimate_cost(self, candidates: list[Candidate]) -> dict:
        """Measured reference time scaled by nbf^p (see `smeltery.cost`); None outside what was measured."""
        quantity, unit = "wall_time", "s"
        cal = rhf_calibration()
        if self.basis != cal.basis:
            return _unmeasured_cost(f"calibrated for {cal.basis} only, tier is {self.basis}")
        if not candidates or any(not c.poses for c in candidates):
            return _unmeasured_cost("poses not built yet, so the SCF count is unknown")
        total, max_nbf = 0.0, 0
        for c in candidates:
            for pose in c.poses:
                nbf = sto3g_basis_functions_strict(list(pose.symbols))
                if nbf is None:
                    return _unmeasured_cost(f"{c.name}: element outside the STO-3G table")
                total += cal.predicted_seconds_per_pose(nbf)
                max_nbf = max(max_nbf, nbf)
        n = sum(len(c.poses) for c in candidates)
        return {
            "quantity": quantity,
            "unit": unit,
            "predicted": total,
            "basis": f"{n} poses x (vacuum + field RHF) at {cal.basis}; measured {cal.reference_name} "
            f"({cal.reference_nbf} bf) {cal.reference_seconds:.3g} s scaled by nbf^{cal.exponent:.2f} "
            f"(fit on calibration set), reference iteration count assumed; {cal.machine}"
            f"{cal.extrapolation_note(max_nbf)}",
        }

    @property
    def n_rungs(self) -> int:
        """Rung 0 (the base settings) plus one per remedy."""
        return 1 + len(self.remedies)

    def rung_kwargs(self, rung: int) -> dict:
        """The `run_rhf` keyword arguments of `rung`: the base settings, then remedy `rung` on top."""
        if not 0 <= rung < self.n_rungs:
            raise ValueError(f"rung {rung} outside the ladder 0..{self.n_rungs - 1}")
        kw = _scf_kwargs(self.energy_conv, self.density_conv, self.max_iter)
        if rung:
            kw.update(self.remedies[rung - 1])
        return kw

    def scf(self, ferric, mol, bs, charges, rung: int, dm0=None):
        """One SCF of one leg at `rung` (`charges` None = vacuum); returns (result, wall seconds).

        `dm0` is a converged AO density to start from (`guess_from`). ferric refuses it beside `guess`
        or `guess_basis`, so a remedy rung that sets a guess drops it: the rung asked for that starting
        point by name, and a rung exists to try somewhere else when the first attempt failed.
        """
        kw = self.rung_kwargs(rung)
        if dm0 is not None and not ("guess" in kw or "guess_basis" in kw):
            kw["dm0"] = dm0
        t0 = time.perf_counter()
        res = ferric.run_rhf(mol, bs, **kw) if charges is None else ferric.run_rhf(mol, bs, point_charges=charges, **kw)
        return res, time.perf_counter() - t0

    def _climb(self, ferric, mol, bs, charges, cand: str, pose: int, leg: str, checkpoint=None, dm0=None):
        """One leg up the ladder until it converges or the rungs run out; every SCF logged. Returns (result, rung).
        `checkpoint` (`smeltery.checkpoint.ScfCheckpoint`): a rung it already holds is replayed, not recomputed, and
        every rung computed is appended to it."""
        earlier: list[dict] = []
        for rung in range(self.n_rungs):
            row = checkpoint.get(cand, pose, leg, rung) if checkpoint is not None else None
            if row is None:
                # `dm0` is passed ONLY when there is a density to pass. `scf` is a seam that tests replace
                # with their own stub (tests/test_run_resume.py, tests/test_stage_reuse.py), and those stubs
                # take the signature this method had before `guess_from` existed; an unconditional keyword
                # would break every one of them for a value that is None in the default configuration.
                extra = {"dm0": dm0} if dm0 is not None else {}
                res, secs = self.scf(ferric, mol, bs, charges, rung, **extra)
                row = {**_calc_entry(cand, pose, leg, res, res.energy, secs), "rung": rung}
                row = refuse_false_convergence(row, earlier)
                if checkpoint is not None:
                    checkpoint.put(row)
            else:
                res = _replayed(row)
            self.calc_log.append(row)
            if row["converged"]:
                return res, rung
            earlier.append(row)
        return _NotConverged(res), rung

    def _fail(self, cand: str, pose: int, leg: str, res, rung: int) -> None:
        """Record one leg that failed every rung: what the engine said at the last rung and what the ladder refused."""
        last = self.calc_log[-1] if self.calc_log else {}
        bits = [f"SCF did not converge on any of {rung + 1} rung(s)"]
        exit_reason = getattr(res, "exit_reason", None)
        if exit_reason is not None:
            bits.append(f"engine exit_reason {exit_reason!r} at the last rung")
        if last.get("refused"):
            bits.append(str(last["refused"]))
        self.failures.append(
            {
                "candidate": cand,
                "pose": pose,
                "leg": leg,
                "outcome": "not_converged",
                "reason": "; ".join(bits),
                "rungs_tried": list(range(rung + 1)),
            }
        )

    def run(self, candidates: list[Candidate], ctx: dict) -> None:
        for cand in candidates:
            require_passing_poses(cand, ctx)
        import ferric

        charges, bs, checkpoint = _field_context(self, ferric, ctx)  # checkpoint: smeltery.checkpoint, or None
        self.calc_log = []
        self.failures = []
        for cand in candidates:
            vals, rungs = [], []
            charge = _net_charge(cand.smiles)  # the SMILES' formal charges: never score an ion as a neutral molecule
            # `guess_from="pose"`: the previous pose's converged VACUUM density, carried within this
            # candidate only (another molecule has another nao, and ferric refuses a mismatched dm0).
            carried = None
            for i, pose in enumerate(cand.poses):
                mol = ferric_molecule(ferric, pose, pose_label(cand.name, i), charge)
                vac, vr = self._climb(
                    ferric,
                    mol,
                    bs,
                    None,
                    cand.name,
                    i,
                    "vacuum",
                    checkpoint,
                    dm0=carried if self.guess_from == "pose" else None,
                )
                if self.on_scf_failure == "drop" and not vac.converged:
                    self._fail(cand.name, i, "vacuum", vac, vr)  # the field leg is not run: its value would not be used
                    vals.append(float("nan"))
                    rungs.append(float("nan"))
                    carried = None  # never carry a density that did not converge
                    continue
                if self.guess_from == "pose":
                    carried = _density_of(vac)
                # The field leg starts from the vacuum leg's density at the SAME geometry: identical AOs,
                # only the one-electron potential differs. A REPLAYED vacuum leg (from the checkpoint) has
                # no density to give, so `_density_of` returns None and this leg starts cold.
                fld, fr = self._climb(
                    ferric,
                    mol,
                    bs,
                    charges,
                    cand.name,
                    i,
                    "field",
                    checkpoint,
                    dm0=_density_of(vac) if self.guess_from in ("leg", "pose") else None,
                )
                if not (vac.converged and fld.converged):
                    if self.on_scf_failure == "drop" and not fld.converged:
                        self._fail(cand.name, i, "field", fld, fr)
                        vals.append(float("nan"))
                        rungs.append(float("nan"))
                        continue
                    raise RuntimeError(f"{cand.name} pose {i}: SCF did not converge")
                vals.append(interaction_kcal(vac.energy, fld.energy))
                rungs.append(float(max(vr, fr)))
            cand.per_pose["dE_int"] = vals
            if self.remedies:
                cand.per_pose["scf_rung"] = rungs


def _dft_energy(result) -> float:
    """Total energy from a ferric `DftResult`, refusing to double-count dispersion.

    Reads `total_energy`, which every ferric `DftResult` has (ferric after
    mgoldey/ferric#676 also exposes `energy` as an alias; released wheels may
    not), plus `e_scf` and `e_dispersion`. A plain `functional="PBE"` applies
    NO dispersion -- verified: `e_dispersion is None` and `total_energy ==
    e_scf` -- and ferric rejects "PBE-D3"/"PBE-D3BJ"/"PBE+D3" as unknown libxc
    names, so dispersion can only be added through `d3bj_energy`. Should a
    future ferric apply it inside the SCF, `total_energy` would already include
    it and the tier's separate D3 term would double-count, so this raises
    instead of returning a quietly wrong number.
    """
    if getattr(result, "e_dispersion", None) is not None:
        raise RuntimeError(
            "this ferric applied dispersion inside run_dft "
            f"(e_dispersion={result.e_dispersion}, model={getattr(result, 'dispersion_model', None)}); "
            "FieldDftInteraction adds D3(BJ) separately and would double-count it. Drop the separate "
            "d3bj_energy call, or ask for an XC name that carries no dispersion."
        )
    return result.total_energy


class DftMemoryError(RuntimeError):
    """The requested basis would spill ferric's RI tensor to disk; refused before the SCF starts.

    Spilling is a performance cliff, not a gradual tradeoff: `DfK::build`
    re-reads the ENTIRE spilled tensor on every SCF iteration. The message
    names the terms and the two real options (a smaller basis, or a bigger
    budget) rather than letting a run take hours of pure IO.
    """


@dataclass
class FieldDftInteraction:
    """ΔE_int = E_PBE(in point-charge field) − E_PBE(vacuum), per pose, in kcal/mol.

    The DFT counterpart of `FieldInteraction`, and the tier to prefer: RHF has
    no correlation at all, and the field polarizes a correlated density
    differently from an uncorrelated one, so the difference does NOT cancel out
    of ΔE_int.

    Dispersion must be added by hand here: a plain `functional="PBE"` applies
    none (`DftResult.e_dispersion is None`), and ferric rejects "PBE-D3",
    "PBE-D3BJ" and "PBE+D3" as unknown libxc names. `_dft_energy` raises if a
    future ferric starts applying it inside the SCF, rather than double-counting.

    **D3(BJ) is computed and reported, but it does not enter `dE_int`.**
    `ferric.d3bj_energy(mol, functional)` takes only the geometry -- no point
    charges, no density -- so at a FIXED geometry it is identical on both legs
    and cancels exactly in the difference (measured: -0.109504 Ha on both legs
    of the same pose). It is recorded as `E_d3` because it is free (0.002-0.013
    s) and it matters for total energies, for comparing different geometries,
    and for any relaxation; it is NOT the reason to prefer this tier over RHF.
    Anyone reading dispersion into a fixed-geometry ΔE_int is double-counting
    nothing: the term is zero there.

    Both energies are at the same geometry, so the difference is the field's
    interaction energy including the electronic polarization it induces. Unlike
    a total energy, it is comparable between molecules of different formula.

    Memory is checked BEFORE the first SCF (`check_memory`, on by default): at
    def2-SVP these ligands need ~23.5 GB resident and ferric spills the RI
    tensor to disk, which costs roughly a minute per iteration in pure IO.
    """

    #: The same dE_int as the RHF tier, from KS-DFT: a difference, so differences of it mean something.
    is_delta_g = True

    basis: str = "sto-3g"
    functional: str = "PBE"
    energy_conv: float = 1e-10
    density_conv: float = 1e-8
    max_iter: int | None = None  # None leaves ferric's default; a value is passed to both SCFs of every pose
    check_memory: bool = True
    memory_budget_gb: float = 8.0  # ferric's own default [memory] budget; raise only if the box really has it
    #: ferric's exchange builder: None leaves its default (a stored RI-K tensor), 'cosx' (chain-of-spheres) and
    #: 'direct' (recompute each Fock build) never store it, 'link' screens it. This trades wall-clock for memory
    #: WITHOUT changing the basis, so unlike shrinking `basis` it does not change the numbers being compared.
    #: Measured peak RSS per builder on a 714-bf anion: docs/benchmarks/dft_k_builder_memory.md.
    k_builder: str | None = None
    #: Refuse to start unless the machine has at least this much memory FREE (not merely within
    #: `memory_budget_gb`, which is a fixed prediction and cannot see a loaded box). None disables it.
    require_free_gb: float | None = None
    name: str = "field_dft_interaction"
    engines: ClassVar[tuple[str, ...]] = ("ferric",)
    task: ClassVar[str] = "single_point"
    field_provenance: dict | None = None  # set from a `PocketField` in `run`: file digest, pdb2pqr30 version, cutoff
    #: One dict per SCF of the last `run` (candidate, pose, leg, converged, iterations, energy_hartree, seconds).
    calc_log: list[dict] = field(default_factory=list, init=False, repr=False, compare=False)

    def settings(self) -> dict:
        # `k_builder` is reported ONLY when set. `settings()` is hashed into `input_digest`, the identity every
        # run record is addressed by, so adding an always-present key would re-address every existing record for
        # a default nobody chose. An unset builder IS ferric's default, so omitting it leaves those digests
        # byte-identical; setting one is a different calculation path and SHOULD get a different identity.
        extra = {} if self.k_builder is None else {"k_builder": self.k_builder}
        return {
            **extra,
            "method": f"KS-DFT {self.functional} + D3(BJ)",
            "functional": self.functional,
            "dispersion": "D3(BJ), reported as E_d3; cancels in dE_int at fixed geometry",
            "basis": self.basis,
            "energy_conv": self.energy_conv,
            "density_conv": self.density_conv,
            "max_iter": self.max_iter,
            "memory_budget_gb": self.memory_budget_gb if self.check_memory else None,
            "require_free_gb": self.require_free_gb if self.check_memory else None,
            "engine": "ferric",
            "field": self.field_provenance,
        }

    def produces(self) -> dict[str, str]:
        return {"dE_int": "kcal/mol", "E_d3": "kcal/mol"}

    def systematic_floor(self, quantity: str) -> float | None:
        if quantity not in self.produces():
            raise _unknown_quantity(self, quantity)
        # Not measured for this tier. STO-3G is a poor basis for ABSOLUTE energies; the argument that
        # much of that error is common-mode and cancels in a PAIRED ddE (same scaffold atoms, same
        # coordinates on both sides) is the design intent of PairedPoses, not something measured here.
        # Returning a number would dress that expectation up as evidence.
        return None

    def _size(self, pose: Pose) -> DftSize:
        """`DftSize` for one pose. nbf is exact for STO-3G; any other basis is refused, not guessed."""
        if self.basis != "sto-3g":
            raise ValueError(
                f"basis {self.basis!r}: the cost/memory model counts basis functions from the STO-3G "
                "table only. Get nbf from `ferric.shell_info(mol, basis_set)` for another basis."
            )
        return DftSize(n_atoms=len(pose.symbols), n_basis_functions=sto3g_basis_functions(list(pose.symbols)))

    def estimate_cost(self, candidates: list[Candidate]) -> dict:
        """Measured PBE reference scaled by `xc_fock_work` (see `smeltery.cost`); None outside it."""
        quantity, unit = "wall_time", "s"

        # Basis and functional are checked FIRST, and return None rather than raising: an estimator
        # that throws cannot be used to decide whether a run is affordable, which is its whole job.
        # `_size` raises for a non-STO-3G basis, so reaching it with one would turn this into an error.
        if self.functional != "PBE":
            return _unmeasured_cost(f"the reference is PBE, tier is {self.functional}")
        if self.basis != "sto-3g":
            return _unmeasured_cost(f"the reference is sto-3g, tier is {self.basis}")
        if not candidates or any(not c.poses for c in candidates):
            return _unmeasured_cost("poses not built yet, so the SCF count is unknown")
        total = 0.0
        for c in candidates:
            # Unlike the RHF tier there is no element gate here: the XC grid depends on ATOM COUNT, and
            # STO-3G, def2-SVP and D3(BJ) all cover every element in this set (P, S and Cl included) --
            # which is exactly what FieldInteraction.estimate_cost refuses the whole batch over.
            if sto3g_basis_functions_strict(list(c.poses[0].symbols)) is None:
                return _unmeasured_cost(f"{c.name}: element outside the STO-3G table, so nbf cannot be counted")
            total += sum(pbe_seconds_per_pose(self._size(p)) for p in c.poses)
        n = sum(len(c.poses) for c in candidates)
        return {
            "quantity": quantity,
            "unit": unit,
            "predicted": total,
            "basis": f"{n} poses x (vacuum + field {self.functional}) at {self.basis}; measured reference "
            "74 atoms/246 bf, 71.1 s vacuum (16 iters) + 80.7 s in a 624-charge field (18 iters), scaled "
            "by xc_fock_work = nbf^2 x npts; reference iteration count assumed, so a LOWER BOUND for a "
            "slower-converging chemistry",
        }

    def estimate_memory(self, candidates: list[Candidate]) -> dict:
        """Peak resident GB for the largest pose, and whether it fits `memory_budget_gb`.

        `predicted: None` (never an exception) when nbf cannot be counted, so a
        caller -- including `run`'s pre-check -- can tell "does not fit" apart
        from "cannot say", and does not refuse a run over a model limitation.
        """
        if self.basis != "sto-3g":
            return {
                "predicted": None,
                "basis": f"unmeasured: nbf is counted from the STO-3G table only, tier is {self.basis}; "
                "get it from `ferric.shell_info(mol, basis_set)` to check this basis",
            }
        if any(sto3g_basis_functions_strict(list(p.symbols)) is None for c in candidates for p in c.poses):
            return {"predicted": None, "basis": "unmeasured: a pose has an element outside the STO-3G table"}
        sizes = [self._size(p) for c in candidates for p in c.poses]
        if not sizes:
            return {"predicted": None, "basis": "unmeasured: no poses"}
        worst = max(sizes, key=lambda s: s.n_basis_functions)
        # def2-universal-jkfit on these ligands, counted with ferric.shell_info: 3805 aux functions.
        # It is the aux basis run_dft always uses for RI-J, and it does not depend on the orbital basis.
        mem = dft_memory_gb(worst, 3805)
        mem["fits_budget"] = mem["total_gb"] <= self.memory_budget_gb
        mem["budget_gb"] = self.memory_budget_gb
        mem["n_atoms"] = worst.n_atoms
        mem["n_basis_functions"] = worst.n_basis_functions
        return mem

    def run(self, candidates: list[Candidate], ctx: dict) -> None:
        for cand in candidates:
            require_passing_poses(cand, ctx)
        import ferric

        if self.check_memory:
            mem = self.estimate_memory(candidates)
            # "cannot say" (predicted None, e.g. a basis the model cannot count) is NOT "does not fit":
            # refusing to run over a gap in the cost model would block exactly the def2-SVP case someone
            # with more memory legitimately wants. Only a computed overflow refuses.
            if "fits_budget" in mem and not mem["fits_budget"]:
                raise DftMemoryError(
                    f"{self.basis}/{self.functional} on the largest pose ({mem['n_atoms']} atoms, "
                    f"{mem['n_basis_functions']} bf) needs ~{mem['total_gb']:.1f} GB resident "
                    f"(AO cache {mem['ao_cache_gb']:.1f} + RI tensor {mem['ri_tensor_gb']:.1f}), over the "
                    f"{self.memory_budget_gb:.1f} GB budget. ferric would spill the RI tensor to disk and "
                    "re-read it EVERY SCF iteration (~1 min/iteration at 150 MB/s), so this is a cliff, not "
                    "a slowdown. Remedies: pass k_builder='direct' (recompute the integrals each Fock build) "
                    "or 'cosx' (chain-of-spheres) so the K tensor is never stored -- but measure first, because "
                    "on a 429-bf anion 'direct' did NOT cut peak RSS at all (the grid block, RI-J and DIIS "
                    "working set dominate, not the K tensor) and 'cosx' ran over 2x longer than the default "
                    "without finishing; "
                    "use a smaller df_k_aux; raise memory_budget_gb (and FERRIC_MEM_BUDGET_GB) if the machine "
                    "really has the memory; or use a smaller basis -- but note that changing the basis changes "
                    "the numbers, while changing the K builder does not. Pass check_memory=False to run anyway."
                )
            # The budget check above is against a FIXED number, so it passes on a machine that has no
            # memory free right now -- which is how a 2 GB-predicted run thrashed on a box with 4 GB
            # available, paging 5 GB off disk and taking 67 min on a molecule whose peers took 140 s.
            # `require_free_gb` compares against what the machine actually has, so a run that would
            # swap is refused up front instead of stalling. None (the default) keeps the old behaviour.
            if self.require_free_gb is not None:
                free_gb = available_memory_gb()
                if free_gb is not None and free_gb < self.require_free_gb:
                    raise DftMemoryError(
                        f"{free_gb:.1f} GB available, below the {self.require_free_gb:.1f} GB this run "
                        "requires. A DFT process that outgrows free memory does not slow down gracefully: "
                        "it pages the RI tensor off disk every SCF iteration. Free memory and retry, or "
                        "lower require_free_gb (set it to None to disable this check)."
                    )

        charges, bs, checkpoint = _field_context(self, ferric, ctx)  # checkpoint: smeltery.checkpoint, or None
        self.calc_log = []
        for cand in candidates:
            vals: list[float] = []
            d3s: list[float] = []
            charge = _net_charge(cand.smiles)  # the SMILES' formal charges: never score an ion as a neutral molecule
            for i, pose in enumerate(cand.poses):
                mol = ferric_molecule(ferric, pose, pose_label(cand.name, i), charge)
                kw = _scf_kwargs(self.energy_conv, self.density_conv, self.max_iter)
                if self.k_builder is not None:
                    kw["k_builder"] = self.k_builder
                legs: dict[str, dict] = {}
                for leg, pc in (("vacuum", None), ("field", charges)):
                    row = checkpoint.get(cand.name, i, leg) if checkpoint is not None else None
                    if row is None:  # not checkpointed: run it
                        extra = {} if pc is None else {"point_charges": pc}
                        t0 = time.perf_counter()
                        res = ferric.run_dft(mol, bs, functional=self.functional, **extra, **kw)
                        secs = time.perf_counter() - t0
                        # a non-converged energy is logged as-is: `_dft_energy` only refuses double-counted dispersion
                        row = _calc_entry(cand.name, i, leg, res, _dft_energy(res), secs)
                        if checkpoint is not None:
                            checkpoint.put(row)
                    self.calc_log.append(row)
                    legs[leg] = row
                vac, fld = legs["vacuum"], legs["field"]
                if not (vac["converged"] and fld["converged"]):
                    raise RuntimeError(
                        f"{cand.name} pose {i}: SCF did not converge "
                        f"(vacuum={vac['converged']}, field={fld['converged']})"
                    )
                vals.append(interaction_kcal(vac["energy_hartree"], fld["energy_hartree"]))
                # Geometry-only, so it is the same for both legs and cancels in dE_int above. Computed
                # once per pose and reported separately, never folded into dE_int.
                d3s.append(ferric.d3bj_energy(mol, functional=self.functional) * HARTREE_TO_KCAL)
            cand.per_pose["dE_int"] = vals
            cand.per_pose["E_d3"] = d3s


# ---------------------------------------------------------------- surface ESP


class SurfaceEspUnavailableError(RuntimeError):
    """The installed ferric has no `esp_on_surface` binding."""


@dataclass(frozen=True)
class SurfaceEspResult:
    """ESP on a Lebedev vdW surface. `points_ang` (M, 3) in Å; `esp` (M,) in Hartree/e.

    `n_buried` is the number of surface points dropped for lying inside a
    neighbour's scaled vdW sphere, so M excludes them.
    """

    points_ang: np.ndarray
    esp: np.ndarray
    n_buried: int


def surface_esp(
    pose: Pose, result, basis_set, vdw_scale: float = 1.4, n_angular: int = 110, charge: int = 0
) -> SurfaceEspResult:
    """Per-point ESP outside `pose`'s vdW surface from a converged ferric `result`.

    `charge` is the net charge `result` was computed at; the molecule built here must match it.

    The array-valued feature source; `SurfaceEsp` reduces it to scalars for
    `Candidate.per_pose`. Raises `SurfaceEspUnavailableError` on a ferric build
    without the binding rather than falling back to anything.
    """
    import ferric

    if not hasattr(ferric, "esp_on_surface"):
        raise SurfaceEspUnavailableError(
            "this ferric build has no esp_on_surface (added in mgoldey/ferric#359, commit b22183b). "
            "Install ferric at or after that commit."
        )
    mol = ferric.Molecule.from_xyz_string(pose.to_xyz("surface esp"), charge=charge)
    points, esp, n_buried = ferric.esp_on_surface(mol, basis_set, result, vdw_scale=vdw_scale, n_angular=n_angular)
    return SurfaceEspResult(np.asarray(points) / ANGSTROM_TO_BOHR, np.asarray(esp), int(n_buried))


@dataclass
class SurfaceEsp:
    """Surface-ESP descriptor tier: one RHF per pose, then the ESP on its vdW surface.

    Writes scalar summaries to `per_pose` (min and max ESP over the retained
    surface points, and the buried-point count). The full per-point arrays are
    kept in `surfaces[(candidate name, pose index)]` for use as ML features.
    A descriptor, not a ranker: no systematic floor has been measured.
    """

    #: Surface ESP extrema and a buried-atom count are descriptors, not energies to subtract.
    is_delta_g = False

    basis: str = "sto-3g"
    vdw_scale: float = 1.4
    n_angular: int = 110
    energy_conv: float = 1e-10
    density_conv: float = 1e-8
    name: str = "surface_esp"
    engines: ClassVar[tuple[str, ...]] = ("ferric",)
    task: ClassVar[str] = "single_point"
    surfaces: dict[tuple[str, int], SurfaceEspResult] = field(default_factory=dict)

    def settings(self) -> dict:
        return {
            "method": "RHF",
            "basis": self.basis,
            "vdw_scale": self.vdw_scale,
            "n_angular": self.n_angular,
            "energy_conv": self.energy_conv,
            "density_conv": self.density_conv,
            "engine": "ferric",
        }

    def produces(self) -> dict[str, str]:
        return {"esp_surface_min": "Eh/e", "esp_surface_max": "Eh/e", "n_buried": "count"}

    def systematic_floor(self, quantity: str) -> float | None:
        if quantity not in self.produces():
            raise _unknown_quantity(self, quantity)
        return None  # basis / surface-definition sensitivity not yet measured

    def estimate_cost(self, candidates: list[Candidate]) -> dict:
        return {
            "quantity": "wall_time",
            "unit": "s",
            "predicted": None,
            "basis": "unmeasured: one RHF plus a surface ESP evaluation per pose; not calibrated",
        }

    def run(self, candidates: list[Candidate], ctx: dict) -> None:
        for cand in candidates:
            require_passing_poses(cand, ctx)
        import ferric

        bs = ferric.BasisSet.bundled(self.basis)
        for cand in candidates:
            lo, hi, buried = [], [], []
            charge = _net_charge(cand.smiles)
            for i, pose in enumerate(cand.poses):
                mol = ferric_molecule(ferric, pose, pose_label(cand.name, i), charge)
                res = ferric.run_rhf(mol, bs, energy_conv=self.energy_conv, density_conv=self.density_conv)
                if not res.converged:
                    raise RuntimeError(f"{cand.name} pose {i}: SCF did not converge")
                s = surface_esp(pose, res, bs, self.vdw_scale, self.n_angular, charge=charge)
                if s.esp.size == 0:
                    raise RuntimeError(f"{cand.name} pose {i}: every surface point is buried")
                self.surfaces[(cand.name, i)] = s
                lo.append(float(s.esp.min()))
                hi.append(float(s.esp.max()))
                buried.append(float(s.n_buried))
            cand.per_pose["esp_surface_min"] = lo
            cand.per_pose["esp_surface_max"] = hi
            cand.per_pose["n_buried"] = buried


# ---------------------------------------------------------------- GFN2-xTB

XTB = "xtb"
# Measured xtb-vs-DFT mean absolute error; the floor may not be reported below it.
XTB_VS_DFT_MAE_KCAL = 0.825
_XTB_ENERGY_RE = re.compile(r"TOTAL ENERGY\s+(-?\d+\.\d+)\s+Eh")


class XtbUnavailableError(RuntimeError):
    """Raised when the `xtb` binary is not on PATH."""


XTB_MISSING_MESSAGE = (
    "the `xtb` binary is not on PATH. xtb is a pinned external binary, not a Python "
    "dependency (tblite has no external point charges): install xtb 6.7.x and put it "
    "on PATH, or set XTB_PREFIX to its install prefix"
)


def xtb_path() -> str | None:
    return shutil.which(XTB)


def _xtb_env() -> dict[str, str]:
    """Environment for xtb: libxtb/parameter paths, and every thread pool forced to 1.

    Parallelism is across processes (one xtb per pose); libxtb is not thread-safe.
    """
    prefix = Path(os.environ.get("XTB_PREFIX", Path.home() / ".local"))
    env = dict(os.environ)
    libdirs = [str(prefix / "lib" / "x86_64-linux-gnu"), str(prefix / "lib")]
    if env.get("LD_LIBRARY_PATH"):
        libdirs.append(env["LD_LIBRARY_PATH"])
    env["LD_LIBRARY_PATH"] = ":".join(libdirs)
    env.setdefault("XTBPATH", str(prefix / "share" / "xtb"))
    for var in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
        env[var] = "1"
    return env


def xtb_version() -> str | None:
    """Version reported by `xtb --version`, or None if xtb is absent."""
    if xtb_path() is None:
        return None
    out = subprocess.run([XTB, "--version"], capture_output=True, text=True, env=_xtb_env())
    text = out.stdout + out.stderr
    m = re.search(r"xtb version\s+(\S+)", text)
    return m.group(1) if m else (text.strip() or None)


def xtb_singlepoint(symbols, coords_ang, charge: int = 0, point_charges_bohr=(), timeout: float = 600.0) -> float:
    """GFN2-xTB total energy in Hartree. `point_charges_bohr` rows are (q, x, y, z), x y z in BOHR.

    xtb reads the `pcharge` file in its working directory, in Bohr. A file passed
    through `--input` is silently ignored, so it is written to the work dir instead.
    Raises on any failure; never returns a placeholder energy.
    """
    if xtb_path() is None:
        raise XtbUnavailableError(XTB_MISSING_MESSAGE)
    if len(symbols) != len(coords_ang):
        raise ValueError(f"{len(symbols)} symbols but {len(coords_ang)} coordinates")
    with tempfile.TemporaryDirectory(prefix="smeltery-xtb-") as wd_name:
        wd = Path(wd_name)
        lines = [str(len(symbols)), ""]
        lines += [f"{s:<3s} {x:16.10f} {y:16.10f} {z:16.10f}" for s, (x, y, z) in zip(symbols, coords_ang, strict=True)]
        (wd / "mol.xyz").write_text("\n".join(lines) + "\n", encoding="utf-8")
        rows = list(point_charges_bohr)
        if rows:
            body = [str(len(rows))] + [f"{q:18.10f} {x:18.10f} {y:18.10f} {z:18.10f}" for q, x, y, z in rows]
            (wd / "pcharge").write_text("\n".join(body) + "\n", encoding="utf-8")
        proc = subprocess.run(
            [XTB, "mol.xyz", "--gfn", "2", "--chrg", str(charge)],
            cwd=wd,
            env=_xtb_env(),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    m = _XTB_ENERGY_RE.search(proc.stdout)
    if proc.returncode != 0 or m is None:
        raise RuntimeError(f"xtb exited {proc.returncode} without a TOTAL ENERGY: {proc.stderr.strip()[:300]}")
    return float(m.group(1))


_XTB_GRADIENT_RE = re.compile(
    r"^\s*(-?\d+\.\d+(?:[eEdD][-+]?\d+)?)\s+(-?\d+\.\d+(?:[eEdD][-+]?\d+)?)\s+(-?\d+\.\d+(?:[eEdD][-+]?\d+)?)\s*$"
)
_BOHR_PER_ANG = 1.0 / 0.529177210903


def xtb_energy_gradient(
    symbols, coords_ang, charge: int = 0, point_charges_bohr=(), timeout: float = 600.0
) -> tuple[float, np.ndarray]:
    """GFN2-xTB energy (Hartree) and its gradient w.r.t. the ATOM coordinates (Hartree/Angstrom, shape (n, 3)).

    Same conventions as `xtb_singlepoint` (point charges in Bohr, in a `pcharge` file in the work dir). The
    gradient is read from xtb's Turbomole-style `gradient` file (Hartree/Bohr) and converted. It includes the
    force from the point charges on the atoms; `tests/test_xtb_gradient.py` checks that against finite
    differences. Raises on any failure; never returns a placeholder.
    """
    if xtb_path() is None:
        raise XtbUnavailableError(XTB_MISSING_MESSAGE)
    n = len(symbols)
    if n != len(coords_ang):
        raise ValueError(f"{n} symbols but {len(coords_ang)} coordinates")
    with tempfile.TemporaryDirectory(prefix="smeltery-xtb-") as wd_name:
        wd = Path(wd_name)
        lines = [str(n), ""]
        lines += [f"{s:<3s} {x:16.10f} {y:16.10f} {z:16.10f}" for s, (x, y, z) in zip(symbols, coords_ang, strict=True)]
        (wd / "mol.xyz").write_text("\n".join(lines) + "\n", encoding="utf-8")
        rows = list(point_charges_bohr)
        if rows:
            body = [str(len(rows))] + [f"{q:18.10f} {x:18.10f} {y:18.10f} {z:18.10f}" for q, x, y, z in rows]
            (wd / "pcharge").write_text("\n".join(body) + "\n", encoding="utf-8")
        proc = subprocess.run(
            [XTB, "mol.xyz", "--gfn", "2", "--chrg", str(charge), "--grad"],
            cwd=wd,
            env=_xtb_env(),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        gfile = wd / "gradient"
        gtext = gfile.read_text(encoding="utf-8") if gfile.exists() else ""
    m = _XTB_ENERGY_RE.search(proc.stdout)
    grad_rows = [
        [float(v.replace("D", "e").replace("d", "e")) for v in mm.groups()]
        for mm in (_XTB_GRADIENT_RE.match(line) for line in gtext.splitlines())
        if mm
    ]
    # the file lists n coordinate rows, then n gradient rows; the coordinate rows carry an element symbol, so the
    # numeric-only match above keeps just the gradient rows
    if proc.returncode != 0 or m is None or len(grad_rows) != n:
        raise RuntimeError(
            f"xtb --grad exited {proc.returncode} without an energy and {n} gradient rows "
            f"(got {len(grad_rows)}): {proc.stderr.strip()[:300]}"
        )
    return float(m.group(1)), np.asarray(grad_rows, dtype=float) * _BOHR_PER_ANG


def _net_charge(smiles: str) -> int:
    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        raise ValueError(f"unparseable SMILES: {smiles!r}")
    return sum(a.GetFormalCharge() for a in mol.GetAtoms())


net_charge = _net_charge  # the public name: the SMILES' net formal charge, as every tier scores it


def parity_problem(name: str, electrons: int, charge: int) -> str | None:
    """Why the closed-shell field tiers cannot score `name` (`electrons` electrons at net `charge`), or None when the
    count is even. The message is the tail every caller states it with; the caller names the stage."""
    if electrons % 2:
        return (
            f"{name} has {electrons} electrons at charge {charge:+d}; the field-interaction tier is closed-shell "
            "RHF and is undefined for an odd electron count"
        )
    return None


@dataclass
class Gfn2:
    """GFN2-xTB total energy per pose, in the pocket's point-charge field. A GATE, not a RANKER.

    Use it to reject wrong ionization states and gross failures. Do NOT use it to
    order conformers or analogues that are close in energy: over a 3 kcal/mol span
    xtb-vs-DFT Spearman was 0.011 (n=20), i.e. no ordering information. Its
    measured xtb-vs-DFT MAE is 0.825 kcal/mol, which `systematic_floor` reports.

    xtb is driven as a subprocess (threads forced to 1) and reads point charges in
    BOHR; `PointCharge` is Angstrom and is converted once, via `as_ferric_bohr`.
    The net charge comes from the SMILES formal charges. With no field, the value
    is the vacuum energy.
    """

    #: E_gfn2 is a TOTAL energy and a gate: over a 3 kcal/mol span its ordering against DFT was Spearman 0.011 (n =
    #: 20), so neither its order nor its differences carry information.
    is_delta_g = False

    #: Where the floor below comes from, and what it answers for: it was measured for GFN2-xTB against DFT single
    #: points at STO-3G, on one molecule's 20 conformers. docs/tiers/gfn2.md states that it does not transfer to
    #: another basis or another molecule, and this is that statement as data (`floor_at_settings`).
    floors_measured_at = {"E_gfn2": MeasuredAt(method="GFN2-xTB", source="docs/tiers/gfn2.md, systematic floor (M16)")}

    name: str = "gfn2"
    engines: ClassVar[tuple[str, ...]] = ("xtb",)
    task: ClassVar[str] = "single_point"
    field_provenance: dict | None = None

    def settings(self) -> dict:
        return {
            "method": "GFN2-xTB",
            "engine": "xtb subprocess, threads=1",
            "role": "gate, not ranker",
            "xtb_version": xtb_version(),  # the build, not its path: see engines.key_identity
            "point_charge_unit": "bohr",
            "field": self.field_provenance,
        }

    def produces(self) -> dict[str, str]:
        return {"E_gfn2": "kcal/mol"}  # total energy: a gate on ionization state / failure, NOT a ranker

    def systematic_floor(self, quantity: str) -> float | None:
        if quantity != "E_gfn2":
            raise _unknown_quantity(self, quantity)
        return floor_at_settings(self, quantity, XTB_VS_DFT_MAE_KCAL)

    def estimate_cost(self, candidates: list[Candidate]) -> dict:
        return {"xtb_runs": sum(len(c.poses) for c in candidates), "kind": "xtb subprocess, ~0.1-1 s each"}

    def run(self, candidates: list[Candidate], ctx: dict) -> None:
        for cand in candidates:
            require_passing_poses(cand, ctx)
        field = ctx.get("field", [])
        self.field_provenance = getattr(field, "provenance", None)
        charges = ferric_charges(field)  # Bohr
        for cand in candidates:
            q = _net_charge(cand.smiles)
            cand.per_pose["E_gfn2"] = [
                xtb_singlepoint(p.symbols, p.coords_ang, q, charges) * HARTREE_TO_KCAL for p in cand.poses
            ]


# ---------------------------------------------------------------- designability


class SaScoreUnavailableError(ImportError):
    """RDKit's contrib `sascorer` is not importable."""


def _sascorer():
    """RDKit's bundled SA_Score contrib module, which is not on the import path by default."""
    import os
    import sys

    from rdkit.Chem import RDConfig

    path = os.path.join(RDConfig.RDContribDir, "SA_Score")
    if path not in sys.path:
        sys.path.append(path)
    try:
        import sascorer
    except ImportError as e:  # pragma: no cover - a stripped RDKit install
        raise SaScoreUnavailableError(
            "RDKit's contrib SA_Score is not importable; it ships with the rdkit wheel under "
            f"{path}. Install the full rdkit (extra 'rdkit') rather than rdkit-stubs."
        ) from e
    return sascorer


@dataclass
class Designability:
    """Would a chemist make this? Properties, drift from the parent, and synthetic accessibility.

    **Why this tier exists.** Every other tier here measures validity (does it parse, are the bonds
    sane, does the scaffold hold) or energy. None asks whether the molecule is worth making, and that
    gap biases the funnel in a specific direction: a fixed-geometry interaction energy gets more
    negative as atoms are added, so a generator that invents large, greasy, hard-to-make substituents
    scores BETTER on `dE_int` than a conservative one. Measured on the gen-compare set, the two
    generators' grown mass differs by a median 7 vs 2 heavy atoms, so that bias is live, not
    hypothetical.

    **The parent is the reference, not a Lipinski box.** `ctx["parent"]` is a real drug-like molecule,
    so what matters is the DRIFT a substituent causes: `d_mw`, `d_logp`, `d_sa`, `d_qed`. Absolute
    values are dominated by the shared scaffold and say little about the generator. The parent's own
    absolute values are recorded in `settings()` so a reader can reconstruct them.

    **What each number is, and is not:**

    * `sa_score` -- Ertl & Schuffenhauer synthetic accessibility, 1 (easy) to 10 (hard), from RDKit's
      contrib `sascorer`. A fragment-contribution heuristic, NOT a retrosynthesis: it is a screen for
      a tail of implausible chemistry, and a single value carries no verdict.
    * `qed` -- a drug-likeness composite fitted to ORAL DRUGS. A scaffold-grown analogue of one
      specific parent is not what it was fitted to, so `d_qed` is reported but should not be ranked on.
    * `mw`, `logp`, `tpsa` -- RDKit descriptors (`MolWt`, `Crippen.MolLogP`, `TPSA`). `logp` is a
      calculated estimate, not a measurement.

    Structural alerts are deliberately NOT computed here: `smeltery.properties.RdkitAlertProvider`
    already covers PAINS/Brenk/NIH with its own licence provenance, and duplicating it would give two
    numbers that could disagree.

    A descriptor tier, not a gate and not a ranker: no threshold is applied and no systematic floor
    has been measured, so `systematic_floor` returns None for every quantity.
    """

    #: Descriptors and drift, not energies; `paired_delta` would read a QED difference as a free energy.
    is_delta_g = False

    name: str = "designability"
    engines: ClassVar[tuple[str, ...]] = ("rdkit",)
    task: ClassVar[str] = "descriptors"
    #: Reported alongside each drift so a reader sees what regime the parent itself sits in.
    parent_properties: dict | None = None

    _KEYS = ("mw", "logp", "tpsa", "qed", "sa_score", "heavy_atoms")
    _DRIFT = ("d_mw", "d_logp", "d_tpsa", "d_qed", "d_sa", "d_heavy")

    def settings(self) -> dict:
        import rdkit

        return {
            "properties": "RDKit MolWt, Crippen.MolLogP, TPSA, QED",
            "sa_score": "Ertl & Schuffenhauer, RDKit contrib sascorer, 1 (easy) to 10 (hard)",
            "reference": "ctx['parent']; drift is analogue minus parent",
            "alerts": "not computed here; see smeltery.properties.RdkitAlertProvider (PAINS/Brenk/NIH)",
            "rdkit": rdkit.__version__,
            "parent_properties": self.parent_properties,
        }

    def produces(self) -> dict[str, str]:
        units = {
            "mw": "g/mol",
            "logp": "log units (calculated)",
            "tpsa": "A^2",
            "qed": "0-1 (unitless)",
            "sa_score": "1-10 (unitless)",
            "heavy_atoms": "count",
            "d_mw": "g/mol",
            "d_logp": "log units (calculated)",
            "d_tpsa": "A^2",
            "d_qed": "0-1 (unitless)",
            "d_sa": "1-10 (unitless)",
            "d_heavy": "count",
        }
        return units

    def systematic_floor(self, quantity: str) -> float | None:
        if quantity not in self.produces():
            raise _unknown_quantity(self, quantity)
        return None  # not measured; these are descriptors, not calibrated predictions

    def estimate_cost(self, candidates: list[Candidate]) -> dict:
        return {
            "quantity": "wall_time",
            "unit": "s",
            "predicted": None,
            "basis": "unmeasured; RDKit descriptors on a SMILES are sub-millisecond and pose-independent",
        }

    @staticmethod
    def _properties(smiles: str) -> dict:
        from rdkit.Chem import QED, Crippen, Descriptors

        mol = Chem.MolFromSmiles(smiles)
        if mol is None:
            raise ValueError(f"unparseable SMILES: {smiles!r}")
        return {
            "mw": float(Descriptors.MolWt(mol)),
            "logp": float(Crippen.MolLogP(mol)),
            "tpsa": float(Descriptors.TPSA(mol)),
            "qed": float(QED.qed(mol)),
            "sa_score": float(_sascorer().calculateScore(mol)),
            "heavy_atoms": int(mol.GetNumHeavyAtoms()),
        }

    def run(self, candidates: list[Candidate], ctx: dict) -> None:
        parent: Candidate = ctx["parent"]
        ref = self._properties(parent.smiles)
        self.parent_properties = {k: round(v, 3) for k, v in ref.items()}
        for cand in candidates:
            p = self._properties(cand.smiles)
            values = dict(p)
            values.update(
                {
                    "d_mw": p["mw"] - ref["mw"],
                    "d_logp": p["logp"] - ref["logp"],
                    "d_tpsa": p["tpsa"] - ref["tpsa"],
                    "d_qed": p["qed"] - ref["qed"],
                    "d_sa": p["sa_score"] - ref["sa_score"],
                    "d_heavy": p["heavy_atoms"] - ref["heavy_atoms"],
                }
            )
            # Every quantity here is a function of the SMILES alone, so the value is CONSTANT across a
            # candidate's poses. It is still written pose-major, once per pose, because `per_pose` is
            # the only channel the Tier protocol and the run record have: a second channel would mean
            # two places to look for a result. The repetition is therefore intentional and not a
            # per-pose dependence -- averaging these across poses is a no-op, and their SEM is zero.
            n = max(len(cand.poses), 1)
            for key, value in values.items():
                cand.per_pose[key] = [value] * n


# ---------------------------------------------------------------- force field


class ForceFieldTypingError(RuntimeError):
    """The force field has no parameters for this molecule; no energy is fabricated."""


class ForceFieldBackendMissing(ImportError):
    """The OpenMM path needs packages pip alone cannot install; the message says how to get them."""


OPENMM_ENVIRONMENT_HINT = (
    "the force-field path 'openmm' needs openmm, openmmforcefields and openff-toolkit, and "
    "openff-toolkit (with AmberTools for AM1-BCC charges) is not installable from PyPI "
    "(its only release is yanked). Create the conda-forge environment: "
    "`micromamba create -n smeltery-ff -f environment-openff.yml` "
    "(see docs/environments.md, section 'OpenMM force-field path')"
)


def _import_openmm_stack():
    """(openmm, unit, Molecule, SMIRNOFFTemplateGenerator, versions); raise with the install route."""
    try:
        import openff.toolkit
        import openmm
        import openmmforcefields
        from openff.toolkit import Molecule
        from openmm import unit
        from openmmforcefields.generators import SMIRNOFFTemplateGenerator
    except ImportError as exc:
        raise ForceFieldBackendMissing(f"{OPENMM_ENVIRONMENT_HINT} (import failed: {exc})") from exc
    versions = {
        "openmm": openmm.__version__,
        "openff-toolkit": openff.toolkit.__version__,
        "openmmforcefields": openmmforcefields.__version__,
    }
    return openmm, unit, Molecule, SMIRNOFFTemplateGenerator, versions


@dataclass
class ForceField:
    """Force-field energies per pose: at the pose as given, and after relaxing a COPY.

    Two paths, the same contract. `path="mmff"` (RDKit, core) writes `E_mmff` and
    `E_mmff_relaxed`; `path="openmm"` (OpenMM + a SMIRNOFF/OpenFF ligand force field,
    an optional environment) writes `E_openmm` and `E_openmm_relaxed`. The first is
    the energy at the incoming geometry, the second after minimizing a copy, so their
    difference is the pose's strain. The tier NEVER writes coordinates back: a quantum
    tier after it scores the pose it was handed, not a force-field-relaxed one (the
    ferric PR #325 defect). A non-converged minimization raises rather than reporting
    a half-relaxed energy, and so does a molecule the force field cannot parameterize.

    A descriptor and a gate, not a ranker: force-field energies are not comparable
    across formulas and no systematic floor has been measured. OpenMM energies are
    kJ/mol and are converted to kcal/mol (`KJ_PER_KCAL`). The OpenMM path is a
    vacuum, ligand-only calculation (no receptor, no solvent, no cutoff). Its partial
    charges (AM1-BCC) are computed once per SMILES per tier instance, independent of the pose (a fresh
    instance may differ: 0.016 kcal/mol on ibuprofen, none on aspirin; docs/environments.md), so
    strain is not contaminated by charges that follow the geometry.
    """

    #: MMFF94 / OpenMM totals are not comparable across formulas and no floor has been measured: a descriptor and a
    #: gate, never a ranker.
    is_delta_g = False

    path: str = "mmff"
    variant: str = "MMFF94"
    max_iters: int = 2000
    ligand_ff: str = "openff_unconstrained-2.2.1.offxml"
    force_tolerance_kj_mol_nm: float = 0.1
    name: str = "forcefield"
    task: ClassVar[str] = "geometry_optimization"  # it minimizes to measure strain against the free minimum
    _cache: dict = field(default_factory=dict, repr=False, compare=False)

    def engines(self) -> tuple[str, ...]:
        """The backend this instance was built with: MMFF94 is RDKit's, the OpenMM path is OpenMM's. A method and
        not a tuple, because a block's engine is not a property of the class here."""
        return ("rdkit",) if self.path == "mmff" else ("openmm", "rdkit")

    def __post_init__(self) -> None:
        if self.path not in ("mmff", "openmm"):
            raise ValueError(f"unsupported force-field path {self.path!r}: use 'mmff' or 'openmm' (issue #18)")
        if self.path == "mmff" and self.variant not in ("MMFF94", "MMFF94s"):
            raise ValueError(f"unknown MMFF variant {self.variant!r}; use 'MMFF94' or 'MMFF94s'")
        if self.path == "openmm":
            _import_openmm_stack()  # fail at construction, with the install route

    @property
    def _keys(self) -> tuple[str, str]:
        return ("E_mmff", "E_mmff_relaxed") if self.path == "mmff" else ("E_openmm", "E_openmm_relaxed")

    def settings(self) -> dict:
        import rdkit

        if self.path == "mmff":
            return {"path": self.path, "variant": self.variant, "max_iters": self.max_iters, "rdkit": rdkit.__version__}
        *_, versions = _import_openmm_stack()
        return {
            "path": self.path,
            "ligand_ff": self.ligand_ff,
            "charges": "AM1-BCC (sqm via openff-toolkit), once per SMILES per tier instance, pose-independent",
            "system": "ligand in vacuum, no cutoff",
            "platform": "Reference",  # double precision; CPU (single) never reached RMS force 1 kJ/mol/nm reliably
            "max_iters": self.max_iters,
            "force_tolerance_kj_mol_nm": self.force_tolerance_kj_mol_nm,
            "energy_unit_native": "kJ/mol",
            "kj_per_kcal": KJ_PER_KCAL,
            "rdkit": rdkit.__version__,
            **versions,
        }

    def produces(self) -> dict[str, str]:
        return {k: "kcal/mol" for k in self._keys}

    def systematic_floor(self, quantity: str) -> float | None:
        if quantity not in self.produces():
            raise _unknown_quantity(self, quantity)
        return None  # not measured

    def estimate_cost(self, candidates: list[Candidate]) -> dict:
        return {
            "quantity": "wall_time",
            "unit": "s",
            "predicted": None,
            "basis": "unmeasured as a tier: see docs/environments.md for the one-molecule timing",
        }

    @staticmethod
    def _check_atom_order(cand: Candidate, pose: Pose, i: int) -> Chem.Mol:
        """The candidate's mol with the pose as its one conformer (a private copy: `pose.coords_ang` is only read)."""
        try:
            return mol_for_pose(cand.smiles, pose)
        except AtomOrderError:
            raise ValueError(f"{cand.name} pose {i}: atom order does not match the SMILES (with H added)") from None

    def _energies(self, cand: Candidate, pose: Pose, i: int) -> tuple[float, float]:
        mol = self._check_atom_order(cand, pose, i)
        if self.path == "openmm":
            return self._energies_openmm(cand, pose, i)
        from rdkit.Chem import rdForceFieldHelpers as ffh

        props = ffh.MMFFGetMoleculeProperties(mol, mmffVariant=self.variant)
        if props is None:
            raise ForceFieldTypingError(f"{cand.name} pose {i}: {self.variant} cannot type this molecule")
        ff = ffh.MMFFGetMoleculeForceField(mol, props)
        e_pose = ff.CalcEnergy()
        if ff.Minimize(maxIts=self.max_iters) != 0:
            raise RuntimeError(f"{cand.name} pose {i}: {self.variant} did not converge in {self.max_iters} iterations")
        return e_pose, ff.CalcEnergy()

    def _openmm_system(self, cand: Candidate):
        """The OpenMM System for the candidate's SMILES; cached, because parameters do not depend on the pose."""
        key = (cand.smiles, self.ligand_ff)
        if key in self._cache:
            return self._cache[key]
        _openmm, _unit, Molecule, SMIRNOFFTemplateGenerator, _ = _import_openmm_stack()
        from openmm import app

        try:
            off_mol = Molecule.from_rdkit(_mol_with_h(cand.smiles), allow_undefined_stereo=True)
            off_mol.assign_partial_charges("am1bcc")  # computed from the molecule alone, never from a pose
            generator = SMIRNOFFTemplateGenerator(molecules=off_mol, forcefield=self.ligand_ff)
            omm_ff = app.ForceField()
            omm_ff.registerTemplateGenerator(generator.generator)
            topology = off_mol.to_topology().to_openmm()
            system = omm_ff.createSystem(topology, nonbondedMethod=app.NoCutoff, constraints=None)
        except Exception as exc:  # noqa: BLE001 - the toolkits raise many unrelated types
            raise ForceFieldTypingError(
                f"{cand.name}: {self.ligand_ff} could not parameterize {cand.smiles!r}: {type(exc).__name__}: {exc}"
            ) from exc
        self._cache[key] = system
        return system

    def _energies_openmm(self, cand: Candidate, pose: Pose, i: int) -> tuple[float, float]:
        openmm, unit, *_ = _import_openmm_stack()
        system = self._openmm_system(cand)
        if system.getNumParticles() != len(pose.symbols):
            raise ValueError(
                f"{cand.name} pose {i}: system has {system.getNumParticles()} atoms, pose has {len(pose.symbols)}"
            )
        integrator = openmm.VerletIntegrator(0.001)  # never stepped: a Context needs one
        context = openmm.Context(system, integrator, openmm.Platform.getPlatformByName("Reference"))
        # a fresh array in nm: `pose.coords_ang` is only read
        context.setPositions(np.array(pose.coords_ang, dtype=float) * (1.0 / NM_TO_ANGSTROM))

        def kcal() -> float:
            kj = context.getState(getEnergy=True).getPotentialEnergy().value_in_unit(unit.kilojoule_per_mole)
            return kj / KJ_PER_KCAL

        e_pose = kcal()
        tol = self.force_tolerance_kj_mol_nm
        openmm.LocalEnergyMinimizer.minimize(context, tol, self.max_iters)
        forces = (
            context.getState(getForces=True)
            .getForces(asNumpy=True)
            .value_in_unit(unit.kilojoule_per_mole / unit.nanometer)
        )
        rms = float(np.sqrt(np.mean(np.asarray(forces) ** 2)))
        if not rms <= tol:  # also catches NaN
            raise RuntimeError(
                f"{cand.name} pose {i}: OpenMM did not converge in {self.max_iters} iterations "
                f"(RMS force {rms:.3g} kJ/mol/nm > tolerance {tol:g})"
            )
        return e_pose, kcal()

    def run(self, candidates: list[Candidate], ctx: dict) -> None:
        for cand in candidates:
            require_passing_poses(cand, ctx)
        k_pose, k_relaxed = self._keys
        for cand in candidates:
            pairs = [self._energies(cand, p, i) for i, p in enumerate(cand.poses)]
            cand.per_pose[k_pose] = [a for a, _ in pairs]
            cand.per_pose[k_relaxed] = [b for _, b in pairs]


# ---------------------------------------------------------------- QM/MM with a covalent cut

#: Scaled-position link-H factor for a cut C-C single bond, 1.09 A / 1.53 A. This is ferric's own
#: `DEFAULT_LINK_SCALE` (ferric-scf qmmm.rs); any other cut bond type must pass `link_scale` explicitly.
CC_LINK_SCALE = 1.09 / 1.53

#: Refuse when the link H lies closer than this to an embedding charge. NOT a measured boundary: it is
#: the midpoint of the two distances in mgoldey/smeltery#19 (a `keep` scheme with a charge 0.443 A from
#: the link H made an optimization DIVERGE; delete-host at 1.305 A converged in 6 steps). Those numbers
#: come from the issue text. A re-run on the Gly3 fixture (tests/data/gly3_ff14sb.json, STO-3G, 40
#: steps) did NOT reproduce a divergence at 0.433 A (keep), 0.90 A (rcd) or 1.47 A (delete-host): all
#: three descended without a step increase; none converged in 40 steps. A 150-step scan (benchmarks/qmmm_link/
#: scan.json, docs/benchmarks/qmmm_link_threshold.md) converged all ten runs, keep down to 0.075 A: no divergence.
#: So the true boundary is system-dependent or unobserved here; this value is a conservative placeholder, a knob.
MIN_LINK_CHARGE_DISTANCE_ANG = (0.443 + 1.305) / 2

BOUNDARY_SCHEMES = ("keep", "delete-host", "rc", "rcd")


class QmmmUnavailableError(RuntimeError):
    """The installed ferric lacks a QM/MM capability this tier needs; nothing is computed."""


class QmmmBoundaryError(ValueError):
    """A QM/MM partition was refused before any SCF: unsafe or ill-defined boundary."""


@dataclass(frozen=True)
class MmParameters:
    """Explicit AMBER-form force-field data for a whole structure, in atom order.

    ferric's `MmTopology` assigns no parameters of its own, so every number here is caller-supplied
    and its source must ride along in `provenance`. Units: e, Angstrom, kcal/mol (the units of
    `ferric.MmTopology.from_amber_units`). `bonds` is also the covalent graph the tier uses to find
    cut bonds, and the graph ferric derives its 1-2/1-3/1-4 exclusions from: one list, so the two
    cannot disagree.
    """

    symbols: tuple[str, ...]
    charges: tuple[float, ...]
    sigmas_angstrom: tuple[float, ...]
    epsilons_kcal: tuple[float, ...]
    bonds: tuple[tuple[int, int, float, float], ...]
    angles: tuple[tuple[int, int, int, float, float], ...] = ()
    torsions: tuple[tuple[int, int, int, int, int, float, float], ...] = ()
    provenance: dict = field(default_factory=dict, compare=False)

    def __post_init__(self) -> None:
        n = len(self.symbols)
        for name in ("charges", "sigmas_angstrom", "epsilons_kcal"):
            if len(getattr(self, name)) != n:
                raise ValueError(f"MmParameters.{name} has {len(getattr(self, name))} entries for {n} atoms")
        for b in self.bonds:
            if not (0 <= b[0] < n and 0 <= b[1] < n and b[0] != b[1]):
                raise ValueError(f"MmParameters bond {b[:2]} is out of range for {n} atoms")
        if not self.provenance:
            raise ValueError("MmParameters needs a non-empty provenance: where did these numbers come from?")

    @classmethod
    def from_json(cls, path: str | Path) -> MmParameters:
        """Read the tests/data/gly3_ff14sb.json layout (atoms[{element,q,sigma_ang,eps_kcal}], bonds, ...).

        Provenance is the file's own `openmm_version`/`forcefield` keys plus the file's SHA-256.
        """
        import hashlib
        import json

        raw = Path(path).read_bytes()
        d = json.loads(raw)
        atoms = d["atoms"]
        return cls(
            symbols=tuple(a["element"] for a in atoms),
            charges=tuple(float(a["q"]) for a in atoms),
            sigmas_angstrom=tuple(float(a["sigma_ang"]) for a in atoms),
            epsilons_kcal=tuple(float(a["eps_kcal"]) for a in atoms),
            bonds=tuple((int(b[0]), int(b[1]), float(b[2]), float(b[3])) for b in d["bonds"]),
            angles=tuple((int(a[0]), int(a[1]), int(a[2]), float(a[3]), float(a[4])) for a in d.get("angles", [])),
            torsions=tuple(
                (int(t[0]), int(t[1]), int(t[2]), int(t[3]), int(t[4]), float(t[5]), float(t[6]))
                for t in d.get("torsions", [])
            ),
            provenance={
                "file": Path(path).name,
                "sha256": hashlib.sha256(raw).hexdigest(),
                "openmm_version": d.get("openmm_version"),
                "forcefield": d.get("forcefield"),
            },
        )

    def topology(self, ferric, bonds=None):
        """A `ferric.MmTopology`. `bonds` overrides the bond list (tests use it to omit a cut bond)."""
        return ferric.MmTopology.from_amber_units(
            list(self.charges),
            list(self.sigmas_angstrom),
            list(self.epsilons_kcal),
            [tuple(b) for b in (self.bonds if bonds is None else bonds)],
            [tuple(a) for a in self.angles],
            [tuple(t) for t in self.torsions],
        )


def _qmmm_api_missing(ferric) -> list[str]:
    missing = [n for n in ("QmmmSystem", "MmTopology", "run_qmmm") if not hasattr(ferric, n)]
    if missing:
        return missing
    return [
        f"QmmmSystem.{m}"
        for m in ("with_link_atoms", "with_boundary_charges", "min_link_to_charge_distance", "qm_molecule")
        if not hasattr(ferric.QmmmSystem, m)
    ]


_CUT_LJ_PROBE: dict[int, tuple[bool, float]] = {}


def cut_lj_exclusions_probe(ferric=None) -> tuple[bool, float]:
    """Does this ferric exclude 1-2/1-3 QM-MM Lennard-Jones pairs across a bonded cut? (ferric #319)

    Behavioural, not version-based: an H2 QM region with one MM atom bonded to it, all sigma 3.4 A
    (carbon-like). Both QM-MM pairs are 1-2 or 1-3 through the bond list, so a ferric that excludes
    them reports LJ = 0 exactly; one that does not reports thousands of kcal/mol. Returns
    `(supported, lj_kcal_per_mol)`. Cached per module object. Costs one two-electron SCF.
    """
    if ferric is None:
        import ferric as ferric_mod

        ferric = ferric_mod
    key = id(ferric)
    if key in _CUT_LJ_PROBE:
        return _CUT_LJ_PROBE[key]
    xyz = [(0.0, 0.0, 0.0), (0.0, 0.0, 0.74), (0.0, 0.0, 2.24)]
    system = ferric.QmmmSystem(["H", "H", "H"], xyz, [0.0, 0.0, 0.0], qm_indices=[0, 1], charge=0)
    top = ferric.MmTopology.from_amber_units(
        [0.0] * 3, [3.4] * 3, [0.1] * 3, [(0, 1, 300.0, 0.74), (1, 2, 300.0, 1.5)], [], []
    )
    res = ferric.run_qmmm(system, "sto-3g", mm_topology=top)
    lj = float(res.mm_energy["lj"]) * HARTREE_TO_KCAL
    out = (abs(lj) < 1e-9, lj)
    _CUT_LJ_PROBE[key] = out
    return out


@dataclass
class Qmmm:
    """Single-point QM/MM (RHF in a fixed-charge field + AMBER-form MM) with a real covalent cut.

    The candidate's poses are conformers of the WHOLE structure (ligand and pocket residues, in the
    atom order of `params`); `qm_indices` picks the QM region by explicit atom index. Every bond in
    `params.bonds` with exactly one QM end is a cut bond. The tier never cuts silently:

    * each cut bond is capped with a scaled-position link H (`link_scale`; default C-C only, any other
      cut bond type needs an explicit scale), and the MM host's charge is treated by `boundary_scheme`
      (default "delete-host", Z1);
    * the partition is refused BEFORE any SCF if the link H lies within
      `min_link_charge_distance_ang` of an embedding charge, if the QM region has an odd electron
      count, or if the installed ferric lacks the link-atom API or does not exclude 1-2/1-3 (and scale
      1-4) QM-MM Lennard-Jones across the cut (ferric #319, fixed by ferric PR #336);
    * `E_mm` is the force field's MM-MM energy plus QM-MM Lennard-Jones (QM-MM Coulomb is in the
      embedding, so it is in `E_qm_embedded`).

    Writes `E_qmmm = E_qm_embedded + E_mm`, all kcal/mol, at the geometry given; it never writes
    coordinates back. It is a single point: no geometry optimization. It is a total energy of a
    partitioned system and depends on the partition, so no systematic floor is claimed.
    `diagnostics[(candidate name, pose index)]` holds the boundary measurements (min link-charge
    distance in Angstrom, cut bonds, MM components).
    """

    #: An embedded total energy per pose; the embedding error is unmeasured and the totals are not differenceable
    #: across formulas.
    is_delta_g = False

    params: MmParameters
    qm_indices: tuple[int, ...]
    qm_charge: int
    basis: str = "sto-3g"
    boundary_scheme: str = "delete-host"
    link_scale: float | None = None
    min_link_charge_distance_ang: float = MIN_LINK_CHARGE_DISTANCE_ANG
    energy_conv: float = 1e-10
    density_conv: float = 1e-8
    name: str = "qmmm"
    engines: ClassVar[tuple[str, ...]] = ("ferric",)
    task: ClassVar[str] = "single_point"
    diagnostics: dict[tuple[str, int], dict] = field(default_factory=dict)

    def __post_init__(self) -> None:
        n = len(self.params.symbols)
        qm = tuple(int(i) for i in self.qm_indices)
        if not qm or len(set(qm)) != len(qm) or any(not 0 <= i < n for i in qm):
            raise ValueError(f"qm_indices must be unique atom indices in [0, {n}); got {self.qm_indices!r}")
        self.qm_indices = qm
        if self.boundary_scheme not in BOUNDARY_SCHEMES:
            raise ValueError(f"unknown boundary_scheme {self.boundary_scheme!r}; use one of {BOUNDARY_SCHEMES}")
        if self.link_scale is not None and not 0.0 < self.link_scale < 1.0:
            raise ValueError(f"link_scale must be in (0, 1), got {self.link_scale}")

    # -- partition ---------------------------------------------------------------------------

    def cut_bonds(self) -> list[tuple[int, int]]:
        """Bonds with exactly one QM end, as (qm atom, mm atom)."""
        qm = set(self.qm_indices)
        return [(b[0], b[1]) if b[0] in qm else (b[1], b[0]) for b in self.params.bonds if (b[0] in qm) != (b[1] in qm)]

    def resolved_link_scale(self) -> float | None:
        """The link scale used: None with no cut; `link_scale` if given; CC_LINK_SCALE for all-C-C cuts; else refuse."""
        cuts = self.cut_bonds()
        if not cuts:
            return None
        if self.link_scale is not None:
            return self.link_scale
        syms = self.params.symbols
        odd = [(a, b) for a, b in cuts if (syms[a], syms[b]) != ("C", "C")]
        if odd:
            raise QmmmBoundaryError(
                f"cut bond(s) {[(f'{syms[a]}{a}', f'{syms[b]}{b}') for a, b in odd]} are not C-C: the default link "
                f"scale ({CC_LINK_SCALE:.4f} = 1.09/1.53) is for a cut C-C bond only; pass link_scale explicitly"
            )
        return CC_LINK_SCALE

    def _require_engine(self, ferric) -> None:
        missing = _qmmm_api_missing(ferric)
        if missing:
            raise QmmmUnavailableError(
                f"this ferric build lacks {missing} (QM/MM link atoms, boundary charges and MmTopology are in "
                "mgoldey/ferric PR #1; the cut-pair LJ exclusions are ferric PR #336, fixing issue #319, in "
                "v0.1.0rc7 and later). Install a ferric at or after v0.1.0rc7."
            )
        if self.cut_bonds():
            ok, lj = cut_lj_exclusions_probe(ferric)
            if not ok:
                raise QmmmUnavailableError(
                    "refusing to cut a covalent bond: this ferric applies QM-MM Lennard-Jones across the bonded cut "
                    f"pair without 1-2/1-3 exclusion (probe LJ = {lj:.1f} kcal/mol, expected 0). That is "
                    "mgoldey/ferric#319, fixed by ferric PR #336 (commit 0251d40, in v0.1.0rc7). Install a ferric "
                    "at or after v0.1.0rc7."
                )

    def _system(self, ferric, pose: Pose, label: str):
        p = self.params
        if tuple(pose.symbols) != p.symbols:
            raise ValueError(f"{label}: pose atoms do not match the MmParameters atom order")
        xyz = [tuple(float(v) for v in row) for row in pose.coords_ang]  # copies; the pose is only read
        sysm = ferric.QmmmSystem(
            list(p.symbols), xyz, list(p.charges), qm_indices=list(self.qm_indices), charge=self.qm_charge
        )
        scale = self.resolved_link_scale()
        bonds = [(b[0], b[1]) for b in p.bonds]
        if scale is not None:
            sysm = sysm.with_link_atoms(bonds, scale)
        sysm = sysm.with_boundary_charges(bonds, self.boundary_scheme)
        if scale is not None:
            d = sysm.min_link_to_charge_distance()  # Angstrom (ferric.pyi); None when there is no charge
            if d is not None and d < self.min_link_charge_distance_ang:
                raise QmmmBoundaryError(
                    f"{label}: link H is {d:.3f} A from the nearest embedding charge, under the "
                    f"{self.min_link_charge_distance_ang:.3f} A threshold (boundary scheme {self.boundary_scheme!r}); "
                    "an unscreened charge this close over-polarizes the QM density (smeltery#19). Move the cut, "
                    "or use a boundary scheme that removes the nearby charge"
                )
        nelec = sysm.qm_molecule().nelec()
        if nelec % 2:
            raise QmmmBoundaryError(
                f"{label}: QM region plus link atoms has {nelec} electrons; RHF needs an even count"
            )
        return sysm

    # -- Tier protocol -------------------------------------------------------------------------

    def settings(self) -> dict:
        cuts = self.cut_bonds()
        return {
            "method": "RHF",
            "basis": self.basis,
            "energy_conv": self.energy_conv,
            "density_conv": self.density_conv,
            "engine": "ferric",
            "qm_indices": list(self.qm_indices),
            "qm_charge": self.qm_charge,
            "cut_bonds": cuts,
            "boundary_scheme": self.boundary_scheme,
            "boundary_charge_treatment": {
                "keep": "none (host charge left in place)",
                "delete-host": "Z1: host (M1) charge zeroed",
                "rc": "RC: host charge moved to M1-M2 bond midpoints",
                "rcd": "RCD: RC with the group dipole preserved",
            }[self.boundary_scheme],
            "link_atom": "scaled-position H" if cuts else None,
            "link_scale": self.link_scale if self.link_scale is not None else (CC_LINK_SCALE if cuts else None),
            "min_link_charge_distance_ang": self.min_link_charge_distance_ang,
            "mm_force_field": dict(self.params.provenance),
            "mm_terms": "MM-MM bonded, LJ and Coulomb plus QM-MM LJ (1-2/1-3 excluded, 1-4 scaled by the topology)",
        }

    def produces(self) -> dict[str, str]:
        return {"E_qmmm": "kcal/mol", "E_qm_embedded": "kcal/mol", "E_mm": "kcal/mol"}

    def systematic_floor(self, quantity: str) -> float | None:
        if quantity not in self.produces():
            raise _unknown_quantity(self, quantity)
        return None  # boundary / basis / force-field sensitivity not yet measured

    def estimate_cost(self, candidates: list[Candidate]) -> dict:
        return {
            "quantity": "wall_time",
            "unit": "s",
            "predicted": None,
            "basis": "unmeasured: one embedded RHF per pose; the RHF calibration does not cover QM/MM",
        }

    def run(self, candidates: list[Candidate], ctx: dict) -> None:
        for cand in candidates:
            require_passing_poses(cand, ctx)
        import ferric

        self._require_engine(ferric)
        top = self.params.topology(ferric)
        # Build and gate EVERY partition before the first SCF, so a refusal costs no compute.
        systems = [
            [self._system(ferric, pose, f"{cand.name} pose {i}") for i, pose in enumerate(cand.poses)]
            for cand in candidates
        ]
        for cand, per_cand in zip(candidates, systems, strict=True):
            e_tot, e_qm, e_mm = [], [], []
            for i, sysm in enumerate(per_cand):
                res = ferric.run_qmmm(
                    sysm,
                    self.basis,
                    energy_conv=self.energy_conv,
                    density_conv=self.density_conv,
                    mm_topology=top,
                )
                if not res.converged:
                    raise RuntimeError(f"{cand.name} pose {i}: SCF did not converge")
                mm = {k: float(v) * HARTREE_TO_KCAL for k, v in res.mm_energy.items()}
                e_qm.append(float(res.energy) * HARTREE_TO_KCAL)
                e_mm.append(mm["total"])
                e_tot.append(e_qm[-1] + e_mm[-1])
                self.diagnostics[(cand.name, i)] = {
                    "min_link_charge_distance_ang": sysm.min_link_to_charge_distance(),
                    "cut_bonds": self.cut_bonds(),
                    "mm_components_kcal": mm,
                }
            cand.per_pose["E_qmmm"] = e_tot
            cand.per_pose["E_qm_embedded"] = e_qm
            cand.per_pose["E_mm"] = e_mm
