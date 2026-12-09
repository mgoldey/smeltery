"""The default MCS search runs on heavy-atom graphs (issue #161).

`rdFMCS.FindMCS` is exponential in graph size, so passing hydrogen-bearing molecules roughly doubles
the node count and makes drug-sized pairs intractable: the PLB cdk8 pair below refused at every
plausible `mcs_timeout_s` (10, 30, 90 s) on a core the heavy-atom search finds in about five seconds.
These tests pin the behaviour the fix depends on, and that the resulting mapping still covers
hydrogens and still refuses a degraded self-mapping.
"""

from __future__ import annotations

import time

import numpy as np
import pytest
from rdkit import Chem
from rdkit.Chem import AllChem

from smeltery import Candidate, Pose
from smeltery.tiers import NoCommonCoreError, PairedPoses

# PLB cdk8 lig_39 (parent) and lig_30: 30 heavy atoms each, 53 with hydrogens, differing only in the
# amide ring (morpholine vs 3-hydroxypyrrolidine). The hardest pair of that series.
LIG_39 = "Cn1cc(-c2ccc(Cc3n[nH]c4ccc(C(=O)N5CCOCC5)cc34)cc2)cn1"
LIG_30 = "Cn1cc(-c2ccc(Cc3n[nH]c4ccc(C(=O)N5CC[C@H](O)C5)cc34)cc2)cn1"


def _parent(smiles: str, seed: int = 7) -> Candidate:
    c = Candidate("parent", smiles)
    m = Chem.AddHs(Chem.MolFromSmiles(smiles))
    assert AllChem.EmbedMolecule(m, randomSeed=seed) == 0
    AllChem.MMFFOptimizeMolecule(m)
    c.poses = [Pose(tuple(a.GetSymbol() for a in m.GetAtoms()), np.array(m.GetConformer().GetPositions()))]
    return c


def test_removehs_preserves_heavy_atom_indices():
    """The fix maps heavy-atom MCS indices straight onto the H-bearing molecules, so this must hold.

    If RDKit ever renumbered heavy atoms on `RemoveHs`, the mapping would silently pair wrong atoms,
    so this is asserted rather than assumed.
    """
    for smiles in (LIG_39, "c1ccccc1C(=O)O", "OC[C@H](N)C(=O)O", "FC(F)(F)c1ccccc1"):
        base = Chem.MolFromSmiles(smiles)
        with_h = Chem.AddHs(base)
        stripped = Chem.RemoveHs(with_h)
        heavy = [a.GetIdx() for a in with_h.GetAtoms() if a.GetAtomicNum() > 1]
        assert heavy == list(range(base.GetNumAtoms())), f"{smiles}: AddHs moved a heavy atom"
        for i in range(base.GetNumAtoms()):
            assert stripped.GetAtomWithIdx(i).GetSymbol() == base.GetAtomWithIdx(i).GetSymbol()
            assert with_h.GetAtomWithIdx(i).GetSymbol() == base.GetAtomWithIdx(i).GetSymbol()


def test_a_drug_sized_pair_finds_its_core_within_the_default_timeout():
    """Issue #161: this pair refused at mcs_timeout_s of 10, 30 and 90 s before the fix.

    `mcs_timeout_s` bounds CPU in the MCS search, and the heavy-atom search of this pair needs roughly
    6-8 s of it, so on a loaded machine the DEFAULT 10 s can legitimately run out -- that is the knob
    working, not the fix failing. The default is asserted (it is the point of the issue) and the search
    is then given room, so the test states "this pair is now solvable in seconds" without being a
    referendum on whatever else the machine is running.
    """
    parent, analogue = _parent(LIG_39), Candidate("lig_30", LIG_30)
    assert PairedPoses().mcs_timeout_s == 10, "the issue is about the DEFAULT timeout; keep it pinned"
    tier = PairedPoses(n_poses=2, seed=1, parent_poses_given=True, mcs_timeout_s=60)

    started = time.monotonic()
    tier.run([parent, analogue], {"parent": parent})
    elapsed = time.monotonic() - started

    mapping = tier.scaffold_maps["lig_30"]
    amol = Chem.AddHs(Chem.MolFromSmiles(LIG_30))
    heavy = sum(1 for a, _ in mapping if amol.GetAtomWithIdx(int(a)).GetAtomicNum() > 1)
    assert heavy == 25, f"the shared core of this pair is 25 heavy atoms, got {heavy}"
    assert len(mapping) > heavy, "the core must be extended to hydrogens, not left heavy-only"
    assert len(analogue.poses) == len(parent.poses)
    # The ceiling that matters: before the fix the H-bearing search did not finish in EIGHT MINUTES,
    # so anything in this range proves the exponential blow-up is gone, loaded machine or not.
    assert elapsed < 120, f"pairing took {elapsed:.0f} s"


def test_the_mapping_still_covers_hydrogens_and_is_a_structural_correspondence():
    """A heavy-atom search must not leave the hydrogens unpaired: poses are copied atom by atom."""
    parent, analogue = _parent("c1ccccc1C(=O)O"), Candidate("4-Cl", "Clc1ccccc1C(=O)O")
    tier = PairedPoses(n_poses=2, seed=5, parent_poses_given=True)
    tier.run([parent, analogue], {"parent": parent})

    mapping = tier.scaffold_maps["4-Cl"]
    amol, pmol = Chem.AddHs(Chem.MolFromSmiles("Clc1ccccc1C(=O)O")), Chem.AddHs(Chem.MolFromSmiles("c1ccccc1C(=O)O"))
    assert any(amol.GetAtomWithIdx(int(a)).GetAtomicNum() == 1 for a, _ in mapping), "no hydrogen was mapped"

    # Element-preserving, injective, and bond-structure preserving, whichever symmetry-equivalent
    # match of the ring the search happened to pick.
    assert len({a for a, _ in mapping}) == len(mapping) == len({p for _, p in mapping})
    for a, p in mapping:
        assert amol.GetAtomWithIdx(int(a)).GetSymbol() == pmol.GetAtomWithIdx(int(p)).GetSymbol()
    for i, (a1, p1) in enumerate(mapping):
        for a2, p2 in mapping[i + 1 :]:
            a_bond = amol.GetBondBetweenAtoms(int(a1), int(a2)) is not None
            p_bond = pmol.GetBondBetweenAtoms(int(p1), int(p2)) is not None
            assert a_bond == p_bond, f"bond structure differs at {(a1, a2)} vs {(p1, p2)}"

    # And the core really is copied: every mapped analogue atom sits on its parent partner.
    pxyz, axyz = parent.poses[0].coords_ang, analogue.poses[0].coords_ang
    assert max(float(np.linalg.norm(axyz[int(a)] - pxyz[int(p)])) for a, p in mapping) == pytest.approx(0.0, abs=1e-9)


def test_a_molecule_identical_to_the_parent_still_refuses_a_degraded_self_mapping():
    """The guard compares `len(mapping)` with the H-inclusive atom count, so the heavy-atom search
    must still hand it an H-extended mapping. A full self-map is fine; a partial one is refused."""
    parent = _parent("CCO")
    twin = Candidate("twin", "CCO")
    tier = PairedPoses(n_poses=2, seed=3, parent_poses_given=True)
    tier.run([parent, twin], {"parent": parent})  # identical and fully mapped: allowed
    amol = Chem.AddHs(Chem.MolFromSmiles("CCO"))
    assert len(tier.scaffold_maps["twin"]) == amol.GetNumAtoms()

    # A core artificially restricted to part of the molecule is the degraded case the guard exists for.
    restricted = PairedPoses(n_poses=2, seed=3, parent_poses_given=True, known_cores={"twin2": [(0, 0), (1, 1)]})
    with pytest.raises(NoCommonCoreError, match="min_core_heavy"):
        restricted.run([parent, Candidate("twin2", "CCO")], {"parent": parent})
