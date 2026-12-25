"""A docked pose must come back in the CALLER's atom order, not the SMILES round trip's.

`restore_hydrogens` builds its topology from a SMILES string, and `VinaProvider.dock` hands it
meeko's rewrite of the ligand SMILES, because meeko's `REMARK SMILES IDX` mapping indexes that
string and not ours. The pose therefore came back in meeko's atom order while every consumer
indexes it by the caller's: the gates, `PairedPoses`' core copy (which copies coordinates BY
INDEX) and the SCF input builder.

MEASURED on benzoic acid, docked into `prebuilt/benzoic-funnel/pocket_pep5.pdbqt` with Vina
1.2.7 and Meeko 0.8.0: ours is `OC(=O)c1ccccc1`, meeko's `O=C(O)c1ccccc1`, which swaps the two
carboxyl oxygens. The element SEQUENCE is identical, so `check_heavy_atom_count` and
`check_full_pose` pass; the molecule is achiral, so the stereo guard cannot fire. What was left
was a hydroxyl hydrogen 2.21 A from the oxygen the caller's topology bonds it to, surfacing far
downstream as PoseBusters rejecting every docked pose on internal_energy and, with that gate off,
as the geometry gate refusing the pose as "not this molecule". Both were the one relabelling.

The anion hid it rather than avoiding it: `[O-]C(=O)c1ccccc1` has no O-H to stretch, so the same
swap is undetectable. That is why this test uses the neutral acid.
"""

from __future__ import annotations

import numpy as np
import pytest

pytest.importorskip("rdkit")

from rdkit import Chem  # noqa: E402
from rdkit.Chem import AllChem  # noqa: E402

from smeltery.docking.united_atom import AtomPairingError, template_order  # noqa: E402

#: Our SMILES and meeko's for the same molecule. Canonically identical, atoms in a different order.
OURS = "OC(=O)c1ccccc1"
MEEKO = "O=C(O)c1ccccc1"


def _built(smiles: str, seed: int = 0xF00D):
    mol = Chem.AddHs(Chem.MolFromSmiles(smiles))
    assert AllChem.EmbedMolecule(mol, randomSeed=seed) == 0
    AllChem.MMFFOptimizeMolecule(mol)
    return mol


def _longest_bond(topology, coords) -> tuple[float, int, int]:
    def span(b):
        i, j = b.GetBeginAtomIdx(), b.GetEndAtomIdx()
        return float(np.linalg.norm(coords[i] - coords[j])), i, j

    return max(span(b) for b in topology.GetBonds())


def test_the_two_smiles_really_do_order_benzoic_acid_differently():
    """The premise. If a future RDKit made these orders agree, the test below would pass vacuously."""
    ours, meeko = Chem.MolFromSmiles(OURS), Chem.MolFromSmiles(MEEKO)
    assert Chem.MolToSmiles(ours) == Chem.MolToSmiles(meeko), "not the same molecule"
    assert [a.GetSymbol() for a in ours.GetAtoms()] == [a.GetSymbol() for a in meeko.GetAtoms()], (
        "the element sequence must MATCH: that is why the count and element guards cannot catch this"
    )
    ours_h = {n.GetIdx() for a in ours.GetAtoms() if a.GetSymbol() == "O" for n in a.GetNeighbors()}
    meeko_h = {n.GetIdx() for a in meeko.GetAtoms() if a.GetSymbol() == "O" for n in a.GetNeighbors()}
    assert ours_h == meeko_h  # both oxygens touch only the carboxyl carbon, so elements alone say nothing


def test_a_pose_in_the_other_order_breaks_a_bond_under_the_callers_topology():
    """The defect itself, without needing vina or meeko installed."""
    caller = _built(OURS)
    pose_in_meeko_order = _built(MEEKO).GetConformer().GetPositions()
    worst, i, j = _longest_bond(caller, pose_in_meeko_order)
    assert worst > 1.8, "expected a stretched bond when a meeko-ordered pose is read as the caller's"
    assert {caller.GetAtomWithIdx(i).GetSymbol(), caller.GetAtomWithIdx(j).GetSymbol()} == {"O", "H"}


def test_template_order_puts_the_pose_back_into_the_callers_order():
    caller = _built(OURS)
    built = _built(MEEKO)
    order = template_order(built, caller)
    fixed = built.GetConformer().GetPositions()[order]
    worst, _, _ = _longest_bond(caller, fixed)
    assert worst < 1.8, f"longest bond still {worst:.2f} A after reordering"


def test_template_order_is_a_bijection_and_keeps_elements():
    caller = _built(OURS)
    built = _built(MEEKO)
    order = template_order(built, caller)
    assert sorted(order) == list(range(caller.GetNumAtoms())), "not a permutation"
    assert [built.GetAtomWithIdx(k).GetSymbol() for k in order] == [a.GetSymbol() for a in caller.GetAtoms()]


def test_template_order_refuses_a_different_molecule():
    with pytest.raises(AtomPairingError):
        template_order(_built("OC(=O)c1ccc(Cl)cc1"), _built(OURS))


def test_template_order_is_identity_for_one_molecule_with_itself():
    caller = _built(OURS)
    assert template_order(caller, caller) == list(range(caller.GetNumAtoms()))


def test_the_provider_returns_the_callers_order():
    """The production path, with Vina's search replaced and meeko's PDBQT and remarks real."""
    pytest.importorskip("meeko", reason="needs the docking extra: pip install 'smeltery[docking]'")
    pytest.importorskip("vina", reason="needs the docking extra: pip install 'smeltery[docking]'")
    from smeltery.docking import Box, VinaProvider

    receptor = "src/smeltery/prebuilt/benzoic-funnel/pocket_pep5.pdbqt"
    caller = _built(OURS)
    result = VinaProvider(exhaustiveness=4, n_poses=2, cpu=1).dock(
        caller, receptor, Box(center=(0.4, -0.1, -0.1), size=(22.0, 16.0, 16.0)), seed=7
    )
    assert result.ok, result.error
    want = [a.GetSymbol() for a in caller.GetAtoms()]
    for k, pose in enumerate(result.poses):
        assert list(pose.symbols) == want, f"pose {k} is not in the caller's atom order"
        worst, i, j = _longest_bond(caller, np.asarray(pose.coords_ang))
        assert worst < 1.8, f"pose {k}: bond {i}-{j} is {worst:.2f} A under the caller's topology"
