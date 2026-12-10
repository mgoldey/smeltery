"""Tier 2 of the relax ladder: GFN2-xTB in the point-charge field + the wall, core held exactly."""

from __future__ import annotations

import numpy as np
import pytest
from rdkit import Chem
from rdkit.Chem import AllChem

from smeltery.config import ConfigError, _validate_pocket_relax
from smeltery.pocket_relax import relax_pose_xtb
from smeltery.tiers import xtb_energy_gradient, xtb_path

pytestmark = pytest.mark.skipif(xtb_path() is None, reason="the xtb binary is not installed")

BOHR = 1.0 / 0.529177210903


def _ethanol():
    mol = Chem.AddHs(Chem.MolFromSmiles("CCO"))
    assert AllChem.EmbedMolecule(mol, randomSeed=3) == 0
    return [a.GetSymbol() for a in mol.GetAtoms()], np.array(mol.GetConformer().GetPositions(), dtype=float)


def _charges(sites, q):
    return [(q, *(np.asarray(s) * BOHR)) for s in sites]


def test_the_xtb_gradient_includes_the_field_and_matches_finite_differences():
    sym, xyz = _ethanol()
    sites = np.array([[3.0, 1.0, 0.5], [-2.5, 2.0, 1.0]])
    pc = _charges(sites, 0.5)
    _, g = xtb_energy_gradient(sym, xyz, 0, pc)
    _, g0 = xtb_energy_gradient(sym, xyz, 0, [])
    assert np.abs(g - g0).max() > 1e-4  # the charges push on the atoms
    for atom, axis in [(2, 0), (4, 1)]:
        h = 1e-3
        up, dn = xyz.copy(), xyz.copy()
        up[atom, axis] += h
        dn[atom, axis] -= h
        fd = (xtb_energy_gradient(sym, up, 0, pc)[0] - xtb_energy_gradient(sym, dn, 0, pc)[0]) / (2 * h)
        assert g[atom, axis] == pytest.approx(fd, rel=2e-2, abs=1e-5)


def test_fixed_atoms_are_bit_for_bit_and_the_wall_keeps_a_negative_charge_site_off_the_oxygen():
    sym, xyz = _ethanol()
    fixed = [0, 1]
    out = (xyz[2] - xyz[1]) / np.linalg.norm(xyz[2] - xyz[1])
    sites = np.array([xyz[2] + 0.6 * out])
    # a POSITIVE charge attracts the oxygen's electrons: without the wall xtb would pull the atom into it
    r = relax_pose_xtb(sym, xyz, 0, fixed, sites, _charges(sites, 1.0), wall_ang=1.75, k=100.0)
    assert r.converged
    assert np.array_equal(r.xyz[fixed], xyz[fixed])
    assert r.min_before_ang < 1.0
    # the wall is soft against a full +1 charge, so the atom settles inside the wall's edge, not at it: the
    # wall's job is to stop it going further in, which the no-wall run shows it would
    free = relax_pose_xtb(sym, xyz, 0, fixed, sites, _charges(sites, 1.0), wall_ang=1.75, k=1e-6)
    assert r.min_after_ang > 1.2
    assert free.min_after_ang < r.min_after_ang - 0.1
    assert r.wall_after > 0.0  # it is working against the attraction
    assert r.n_moved == len(sym) - 2


def test_no_free_atoms_is_a_single_point():
    sym, xyz = _ethanol()
    r = relax_pose_xtb(sym, xyz, 0, list(range(len(sym))), np.array([[30.0, 0, 0]]), [])
    assert r.converged and r.iterations == 0 and r.n_moved == 0
    assert np.array_equal(r.xyz, xyz)


def test_the_config_validates_the_xtb_keys():
    for bad in ({"xtb": "yes"}, {"xtb_max_iter": 0}, {"xtb_workers": 1.5}, {"xtb_max_iter": True}):
        with pytest.raises(ConfigError):
            _validate_pocket_relax({"pocket_relax": bad})
