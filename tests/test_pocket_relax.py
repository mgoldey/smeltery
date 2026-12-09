"""Tier 1 of the relax ladder: MMFF94 + a wall against the pocket sites, core held exactly."""

from __future__ import annotations

import numpy as np
import pytest
from rdkit import Chem
from rdkit.Chem import AllChem

from smeltery import planning
from smeltery.config import StageError
from smeltery.model import Candidate, PointCharge, Pose
from smeltery.pocket_relax import _wall, relax_pose_in_pocket


def _ethanol():
    mol = Chem.AddHs(Chem.MolFromSmiles("CCO"))
    assert AllChem.EmbedMolecule(mol, randomSeed=3) == 0
    return mol, np.array(mol.GetConformer().GetPositions(), dtype=float)


def _closest(xyz, sites):
    return float(np.linalg.norm(xyz[:, None] - sites[None], axis=-1).min())


def test_the_wall_gradient_matches_finite_differences():
    rng = np.random.default_rng(0)
    xyz = rng.normal(size=(5, 3))
    sites = rng.normal(size=(4, 3)) * 0.6
    free = np.array([0, 2, 3])
    _, g = _wall(xyz, free, sites, 1.75, 100.0)
    for atom in free:
        for axis in range(3):
            h = 1e-6
            up, dn = xyz.copy(), xyz.copy()
            up[atom, axis] += h
            dn[atom, axis] -= h
            fd = (_wall(up, free, sites, 1.75, 100.0)[0] - _wall(dn, free, sites, 1.75, 100.0)[0]) / (2 * h)
            assert g[atom, axis] == pytest.approx(fd, rel=1e-5, abs=1e-6)
    assert not g[[1, 4]].any()  # fixed atoms feel no wall force


def test_fixed_atoms_come_back_bit_for_bit_and_the_free_ones_leave_the_site():
    mol, xyz = _ethanol()
    fixed = [0, 1]  # the two carbons
    out = (xyz[2] - xyz[1]) / np.linalg.norm(xyz[2] - xyz[1])
    site = xyz[2] + 0.6 * out  # a charge just beyond the oxygen, 2 A from the fixed carbon: room to swing clear
    sites = np.array([site])
    assert _closest(xyz, sites) < 1.0
    r = relax_pose_in_pocket(mol, xyz, fixed, sites, wall_ang=1.75, k=100.0)
    assert r.converged
    assert np.array_equal(r.xyz[fixed], xyz[fixed])  # exact, not approximately
    assert r.min_before_ang < 1.0 < 1.5 < r.min_after_ang
    assert r.wall_after < 1.0  # kcal/mol: near the wall's edge, not deep inside it
    assert r.n_moved == mol.GetNumAtoms() - 2


def test_with_no_site_in_reach_it_is_plain_mmff():
    mol, xyz = _ethanol()
    far = np.array([[40.0, 40.0, 40.0]])
    r = relax_pose_in_pocket(mol, xyz, [0, 1], far, wall_ang=1.75, k=100.0)
    assert r.converged and r.wall_after == 0.0
    assert r.mmff_after <= r.mmff_before + 1e-9  # a minimization never raises the force-field energy


def test_nothing_free_returns_the_pose_unchanged():
    mol, xyz = _ethanol()
    r = relax_pose_in_pocket(mol, xyz, list(range(mol.GetNumAtoms())), np.array([[0.0, 0.0, 0.0]]))
    assert np.array_equal(r.xyz, xyz) and r.n_moved == 0 and r.converged


def test_the_stage_refuses_a_run_that_has_no_core_map():
    parent = Candidate("p", "CC")
    other = Candidate("q", "CCO")
    other.poses = [Pose(("C",), np.zeros((1, 3)))]
    no_maps = type("Placed", (), {})()  # a [given_poses] placer: it records no common core
    with pytest.raises(StageError, match="needs the paired"):
        planning._relax_in_pocket(
            {"pocket_relax": {}}, [parent, other], parent, no_maps, [PointCharge(-0.5, (0.0, 0.0, 0.0))], [], {}
        )
