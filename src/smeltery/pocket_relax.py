"""Pocket-aware relaxation of a paired analogue's substituent: tier 1 of the relax ladder (MMFF94 + a wall).

`PairedPoses(relax_unmapped=True)` relaxes the unmapped atoms in VACUUM: the substituent knows nothing of the
pocket, so in a tight site it can land inside a pocket atom (PLB cdk8, parent at its crystal pose: lig_28 1.43 A,
lig_30 1.28 A from a charge at the unjittered pose; the field-clash gate then refuses every pose index they
take part in). This relax minimizes MMFF94 plus a flat-bottomed quadratic WALL against every pocket charge
site, with the common core held exactly where the parent pose put it:

    E = E_MMFF94(ligand) + sum over free atoms i, charge sites j with d_ij < wall:  0.5 * k * (wall - d_ij)^2

A point-charge field has no repulsion of its own, so this is the only thing keeping the substituent out of the
protein; it is a steric floor, not a binding model. The wall is not the field-clash threshold: set it a margin
above it (1.75 vs 1.5 A) so a pose that finishes ON the wall still passes the gate.

It cannot rescue a core that already clashes (the core is fixed by design, so that is the parent pose's
problem), and it does not move a pose to a better place; it only stops the substituent from being inside
the pocket. The gate stays the judge of whether a pose is usable.

Tier 2 (`relax_pose_xtb`, opt-in with `xtb = true`) continues from the tier-1 geometry: the same free atoms,
the same fixed core, but the energy is GFN2-xTB in the pocket's point-charge field (xtb reads the charges and
returns their force on the atoms, checked against finite differences) plus the same wall. GFN2 sees the
substituent's electronic structure, which MMFF94 cannot, and sees the field, which MMFF94 does not. The field has
no repulsion for xtb either, so the wall stays: it is what keeps an atom out of an opposite charge.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import numpy as np

from .model import Pose

DEFAULT_WALL_ANG = 1.75
DEFAULT_K_KCAL_PER_ANG2 = 100.0


@dataclass(frozen=True)
class PocketRelaxResult:
    xyz: np.ndarray
    converged: bool
    min_before_ang: float  # closest approach of ANY ligand atom to a charge site, before and after
    min_after_ang: float
    mmff_before: float  # kcal/mol, MMFF94 only (the wall term excluded)
    mmff_after: float
    wall_after: float  # kcal/mol the wall still contributes at the end (0.0 = nothing within the wall)
    n_moved: int  # free atoms


def _wall(xyz: np.ndarray, free: np.ndarray, sites: np.ndarray, wall: float, k: float):
    """Wall energy and its gradient w.r.t. every atom (zero on fixed atoms)."""
    grad = np.zeros_like(xyz)
    if not free.size:
        return 0.0, grad
    diff = xyz[free][:, None, :] - sites[None, :, :]  # (free, sites, 3)
    d = np.linalg.norm(diff, axis=-1)
    inside = d < wall
    pen = np.where(inside, wall - d, 0.0)
    energy = 0.5 * k * float((pen**2).sum())
    safe = np.where(d > 1e-9, d, 1.0)
    grad[free] = ((-k * pen / safe)[..., None] * diff).sum(axis=1)
    return energy, grad


def relax_pose_in_pocket(
    mol,
    xyz: np.ndarray,
    fixed: list[int],
    sites_ang: np.ndarray,
    *,
    wall_ang: float = DEFAULT_WALL_ANG,
    k: float = DEFAULT_K_KCAL_PER_ANG2,
    max_iter: int = 5000,
    label: str = "pose",
) -> PocketRelaxResult:
    """Minimize MMFF94 + wall over every atom not in `fixed`. `mol` is the hydrogen-complete RDKit molecule in the
    pose's atom order; `xyz` the pose's coordinates (Angstrom). Fixed atoms are returned bit for bit."""
    from rdkit import Chem
    from rdkit.Chem import rdForceFieldHelpers as ffh
    from scipy.optimize import minimize

    m = Chem.Mol(mol)
    m.RemoveAllConformers()
    conf = Chem.Conformer(m.GetNumAtoms())
    for i, (x, y, z) in enumerate(xyz):
        conf.SetAtomPosition(i, (float(x), float(y), float(z)))
    m.AddConformer(conf, assignId=True)
    props = ffh.MMFFGetMoleculeProperties(m)
    if props is None:
        raise RuntimeError(f"{label}: MMFF94 cannot type this molecule, so it cannot be relaxed in the pocket")
    ff = ffh.MMFFGetMoleculeForceField(m, props)
    n = m.GetNumAtoms()
    free = np.array([i for i in range(n) if i not in set(fixed)], dtype=int)
    sites = np.asarray(sites_ang, dtype=float)
    x0 = np.asarray(xyz, dtype=float)

    def full(v: np.ndarray) -> np.ndarray:
        x = x0.copy()
        x[free] = v.reshape(-1, 3)
        return x

    def fun(v: np.ndarray):
        x = full(v)
        e_ff = ff.CalcEnergy(x.ravel().tolist())
        g_ff = np.asarray(ff.CalcGrad(x.ravel().tolist()), dtype=float).reshape(-1, 3)
        e_w, g_w = _wall(x, free, sites, wall_ang, k)
        return e_ff + e_w, (g_ff + g_w)[free].ravel()

    def closest(x: np.ndarray) -> float:
        return float(np.linalg.norm(x[:, None, :] - sites[None, :, :], axis=-1).min())

    mmff_before = float(ff.CalcEnergy(x0.ravel().tolist()))
    if free.size == 0:
        return PocketRelaxResult(x0, True, closest(x0), closest(x0), mmff_before, mmff_before, 0.0, 0)
    res = minimize(
        fun, x0[free].ravel(), jac=True, method="L-BFGS-B", options={"maxiter": max_iter, "maxfun": max_iter * 2}
    )
    x1 = full(res.x)
    x1[list(fixed)] = x0[list(fixed)]  # the fixed atoms never moved; this makes "exact copy" hold bit for bit
    return PocketRelaxResult(
        x1,
        bool(res.success),
        closest(x0),
        closest(x1),
        mmff_before,
        float(ff.CalcEnergy(x1.ravel().tolist())),
        _wall(x1, free, sites, wall_ang, k)[0],
        int(free.size),
    )


def relax_candidate_poses(cand, core_atoms: list[int], sites_ang: np.ndarray, **kw) -> list[PocketRelaxResult]:
    """Relax every pose of `cand` in place, holding `core_atoms` (the parent-mapped atoms) fixed."""
    from .gates import mol_for_pose

    out = []
    for i, p in enumerate(cand.poses):
        mol = mol_for_pose(cand.smiles, p)
        r = relax_pose_in_pocket(mol, p.coords_ang, core_atoms, sites_ang, label=f"{cand.name} pose {i}", **kw)
        cand.poses[i] = Pose(p.symbols, r.xyz)
        out.append(r)
    return out


HARTREE_TO_KCAL = 627.5094740631
DEFAULT_XTB_MAX_ITER = 300
DEFAULT_XTB_WORKERS = 4


@dataclass(frozen=True)
class XtbRelaxResult:
    xyz: np.ndarray
    converged: bool
    iterations: int
    min_before_ang: float
    min_after_ang: float
    xtb_before_kcal: float  # GFN2 total energy in the field, wall excluded
    xtb_after_kcal: float
    wall_after: float
    n_moved: int


def relax_pose_xtb(
    symbols,
    xyz: np.ndarray,
    charge: int,
    fixed: list[int],
    sites_ang: np.ndarray,
    point_charges_bohr,
    *,
    wall_ang: float = DEFAULT_WALL_ANG,
    k: float = DEFAULT_K_KCAL_PER_ANG2,
    max_iter: int = DEFAULT_XTB_MAX_ITER,
) -> XtbRelaxResult:
    """Minimize GFN2-xTB (in the point-charge field) + wall over every atom not in `fixed`. Fixed atoms come back
    bit for bit. `point_charges_bohr` rows are (q, x, y, z) in Bohr, as `tiers.ferric_charges` gives them."""
    from scipy.optimize import minimize

    from .tiers import xtb_energy_gradient

    x0 = np.asarray(xyz, dtype=float)
    n = len(x0)
    fixed_set = set(fixed)
    free = np.array([i for i in range(n) if i not in fixed_set], dtype=int)
    sites = np.asarray(sites_ang, dtype=float)
    rows = list(point_charges_bohr)

    def closest(x: np.ndarray) -> float:
        return float(np.linalg.norm(x[:, None, :] - sites[None, :, :], axis=-1).min())

    def energy(x: np.ndarray):
        e, g = xtb_energy_gradient(symbols, x, charge, rows)
        return e * HARTREE_TO_KCAL, g * HARTREE_TO_KCAL

    e_before, _ = energy(x0)
    if free.size == 0:
        return XtbRelaxResult(x0, True, 0, closest(x0), closest(x0), e_before, e_before, 0.0, 0)

    def full(v: np.ndarray) -> np.ndarray:
        x = x0.copy()
        x[free] = v.reshape(-1, 3)
        return x

    def fun(v: np.ndarray):
        x = full(v)
        e, g = energy(x)
        e_w, g_w = _wall(x, free, sites, wall_ang, k)
        return e + e_w, (g + g_w)[free].ravel()

    res = minimize(fun, x0[free].ravel(), jac=True, method="L-BFGS-B", options={"maxiter": max_iter})
    x1 = full(res.x)
    x1[list(fixed)] = x0[list(fixed)]
    e_after, _ = energy(x1)
    return XtbRelaxResult(
        x1,
        bool(res.success),
        int(res.nit),
        closest(x0),
        closest(x1),
        e_before,
        e_after,
        _wall(x1, free, sites, wall_ang, k)[0],
        int(free.size),
    )


def relax_candidate_poses_xtb(
    cand, core_atoms: list[int], sites_ang: np.ndarray, point_charges_bohr, *, workers: int = DEFAULT_XTB_WORKERS, **kw
) -> list[XtbRelaxResult]:
    """Tier 2 over every pose of `cand`, in place, core fixed. One xtb subprocess per energy call, so poses run
    in parallel threads (each subprocess is single-threaded)."""
    from .tiers import net_charge

    q = net_charge(cand.smiles)
    poses = list(cand.poses)

    def one(p: Pose) -> XtbRelaxResult:
        return relax_pose_xtb(p.symbols, p.coords_ang, q, core_atoms, sites_ang, point_charges_bohr, **kw)

    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(poses)))) as ex:
        out = list(ex.map(one, poses))
    for i, (p, r) in enumerate(zip(poses, out, strict=True)):
        cand.poses[i] = Pose(p.symbols, r.xyz)
    return out
