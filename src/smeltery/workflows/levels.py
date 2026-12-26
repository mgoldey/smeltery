"""One level of theory, written the way a chemist writes it, and the calculations smeltery runs at it.

    mmff94                    RDKit's MMFF94 (a geometry built from a SMILES string only)
    gfn2                      GFN2-xTB, through the `xtb` binary
    hf/def2-svp               Hartree-Fock
    pbe-d3bj/def2-tzvp        any functional ferric knows, with -d3bj or -mbd dispersion when written
    rimp2/cc-pvdz             RI-MP2 (auxiliary basis: <basis>-rifit)

`Level.parse` reads one, `Level.check` refuses what this install cannot run before any work, and `Calculator` runs a
calculation through the run's stages (`smeltery.reuse.RunStages.measure_item`), so each one is keyed by its engine and
build, its task, its settings and its input geometry, and an identical one computed earlier is reused.

Closed-shell molecules only: an odd electron count is refused by name rather than run as the wrong state.
"""

from __future__ import annotations

import dataclasses
import functools
import hashlib
import json
import math
import re
import subprocess
import tempfile
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from ..config import ConfigError
from ..model import HARTREE_TO_KCAL

DISPERSION = {"d3bj": "d3bj", "d3(bj)": "d3bj", "mbd": "mbd"}
#: SCF thresholds of every ferric calculation here. Tighter than ferric's own defaults: a conformer energy or a
#: barrier is a difference of two of these, read to 0.01 kcal/mol (1.6e-5 Ha).
SCF = {"energy_conv": 1e-8, "density_conv": 1e-7}
#: The integration grid of every density-functional energy here. ferric 0.1.0rc15's default (75 radial x 110 angular)
#: puts more than 1 kcal/mol of noise on a conformer energy: butane's gauche conformer comes out 0.48 kcal/mol BELOW
#: trans at PBE-D3BJ/def2-TZVP, against +0.60 on this grid, +0.60 on 99 x 590, and a reference of +0.60. ferric's next
#: default (75 x 302) is still 0.11 off there (measured 2026-12-26).
GRID = "defgrid3"


#: A saddle search is finished below these: the largest and the root-mean-square gradient (Hartree/bohr; ferric's own).
SADDLE_FORCE = (4.5e-4, 3.0e-4)
SADDLE_LEG = 15
#: The most forces spent on each step of a relaxed scan (`workflows.scan`).
SCAN_ROUNDS = 8
#: One bohr in Angstrom (CODATA 2018).
BOHR = 0.529177210903


class CalculationError(RuntimeError):
    """One calculation failed. What that costs the run is the workflow's decision."""


@dataclass(frozen=True)
class Geometry:
    """A molecule's atoms, in Angstrom, at a net charge."""

    symbols: tuple[str, ...]
    coords: tuple[tuple[float, float, float], ...]
    charge: int = 0

    @classmethod
    def of(cls, symbols: Sequence[str], coords, charge: int = 0) -> Geometry:
        xyz = np.asarray(coords, dtype=float)
        if xyz.shape != (len(symbols), 3) or not np.isfinite(xyz).all():
            raise ValueError(f"{len(symbols)} atoms need {len(symbols)} finite x y z rows, got shape {xyz.shape}")
        rows = tuple((float(x), float(y), float(z)) for x, y, z in xyz)
        return cls(tuple(symbols), rows, int(charge))

    @property
    def array(self) -> np.ndarray:
        return np.asarray(self.coords, dtype=float)

    @property
    def digest(self) -> str:
        """sha256 of the atoms, coordinates and charge: what a calculation on it is keyed by."""
        doc = {"symbols": self.symbols, "coords": self.coords, "charge": self.charge}
        return hashlib.sha256(json.dumps(doc, sort_keys=True).encode()).hexdigest()

    @property
    def formula(self) -> str:
        n: dict[str, int] = {}
        for s in self.symbols:
            n[s] = n.get(s, 0) + 1
        order = [e for e in ("C", "H") if e in n] + sorted(e for e in n if e not in ("C", "H"))
        return "".join(f"{e}{n[e] if n[e] > 1 else ''}" for e in order)

    def xyz(self, comment: str = "") -> str:
        rows = [f"{s:<3s} {x:16.10f} {y:16.10f} {z:16.10f}" for s, (x, y, z) in zip(self.symbols, self.coords)]
        return "\n".join([str(len(rows)), comment.replace("\n", " "), *rows]) + "\n"


def parse_xyz(text: str, charge: int = 0, where: str = "xyz") -> list[Geometry]:
    """Every frame of an XYZ text, in Angstrom. ConfigError naming `where` for anything that is not one."""
    from rdkit import Chem

    table = Chem.GetPeriodicTable()
    lines = text.splitlines()
    frames, i = [], 0
    while i < len(lines):
        if not lines[i].strip():
            i += 1
            continue
        try:
            n = int(lines[i].split()[0])
            rows = [ln.split() for ln in lines[i + 2 : i + 2 + n]]
            if n < 1 or len(rows) != n:
                raise ValueError(f"{len(rows)} atom lines where {n} were promised")
            symbols = [r[0].capitalize() for r in rows]
            for s in symbols:
                if table.GetAtomicNumber(s) < 1:
                    raise ValueError(f"no element {s!r}")
            frames.append(Geometry.of(symbols, [[float(v) for v in r[1:4]] for r in rows], charge))
        except (ValueError, IndexError, RuntimeError) as e:
            raise ConfigError(f"{where}: not an XYZ geometry at line {i + 1}: {e}") from None
        i += 2 + n
    if not frames:
        raise ConfigError(f"{where}: holds no geometry")
    return frames


def read_xyz(path: Path, charge: int = 0) -> list[Geometry]:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError(f"cannot read the geometry {path}: {e}") from None
    return parse_xyz(text, charge, str(path))


def covalent_radii(symbols: Sequence[str]) -> np.ndarray:
    from rdkit import Chem

    table = Chem.GetPeriodicTable()
    return np.array([table.GetRcovalent(s) for s in symbols])


def bonds(geom: Geometry) -> frozenset[tuple[int, int]]:
    """Which atoms are bonded, read from the distances: closer than 1.25 times the sum of their covalent radii."""
    r, x = covalent_radii(geom.symbols), geom.array
    d = np.linalg.norm(x[:, None] - x[None], axis=-1)
    i, j = np.nonzero(np.triu(d < 1.25 * (r[:, None] + r[None]), 1))
    return frozenset(zip(i.tolist(), j.tolist(), strict=True))


def molecules(geom: Geometry) -> Counter[str]:
    """The separate molecules in a geometry and how many of each, named by which atom is bonded to which (a SMILES
    string with every hydrogen written and no bond orders)."""
    from rdkit import Chem

    m = Chem.RWMol()
    for s in geom.symbols:
        a = Chem.Atom(s)
        a.SetNoImplicit(True)
        m.AddAtom(a)
    for i, j in bonds(geom):
        m.AddBond(i, j, Chem.BondType.SINGLE)
    return Counter(Chem.MolToSmiles(m).split("."))


def isomer(geom: Geometry) -> tuple | None:
    """What `bonds` cannot see: which way round the double bonds and stereocentres are. Two geometries with the same
    bonds are the same isomer when these are equal; a mirror image counts as the same, having the same energy. None
    when RDKit cannot tell which bonds are double.

    Double bonds are read here and not left to RDKit, which takes every one in a small ring to be cis: a
    trans-cyclohexene would pass for cyclohexene."""
    from rdkit import Chem
    from rdkit.Chem import rdDetermineBonds

    m = Chem.MolFromXYZBlock(geom.xyz())
    try:
        rdDetermineBonds.DetermineBonds(m, charge=geom.charge)
    except (ValueError, RuntimeError):
        return None
    x = geom.array
    rank = list(Chem.CanonicalRankAtoms(m, breakTies=False))
    turns = []
    for b in m.GetBonds():
        if b.GetBondType() != Chem.BondType.DOUBLE:
            continue
        ends = []
        for at, other in ((b.GetBeginAtom(), b.GetEndAtomIdx()), (b.GetEndAtom(), b.GetBeginAtomIdx())):
            near = sorted((n.GetIdx() for n in at.GetNeighbors() if n.GetIdx() != other), key=lambda i: rank[i])
            if near and len({rank[i] for i in near}) == len(near):  # else swapping them changes nothing
                ends.append((at.GetIdx(), near[-1]))
        if len(ends) == 2:
            (i, a), (j, c) = ends
            axis = x[j] - x[i]
            u, v = (w - axis * (w @ axis) / (axis @ axis) for w in (x[a] - x[i], x[c] - x[j]))
            turns.append((*sorted((rank[i], rank[j])), "cis" if u @ v > 0 else "trans"))
    names = []
    for flip in (1.0, -1.0):
        conf = m.GetConformer()
        for i, r in enumerate(x):
            conf.SetAtomPosition(i, [float(r[0]), float(r[1]), float(flip * r[2])])
        Chem.AssignStereochemistryFrom3D(m)
        names.append(Chem.MolToSmiles(m))
    return min(names), tuple(sorted(turns))


def closed_shell_problem(geom: Geometry) -> str | None:
    """Why a closed-shell calculation cannot describe `geom`, or None."""
    from rdkit import Chem

    table = Chem.GetPeriodicTable()
    electrons = sum(table.GetAtomicNumber(s) for s in geom.symbols) - geom.charge
    if electrons % 2:
        return f"{geom.formula} has {electrons} electrons at charge {geom.charge:+d}; these workflows are closed-shell"
    return None


@dataclass(frozen=True)
class Level:
    method: str  # "mmff94" | "gfn2" | "hf" | "dft" | "rimp2"
    basis: str | None = None
    functional: str | None = None
    dispersion: str | None = None

    @classmethod
    def parse(cls, text: object) -> Level:
        if not isinstance(text, str) or not text.strip():
            raise ConfigError(f"a level of theory is text such as 'pbe-d3bj/def2-svp', got {text!r}")
        raw = text.strip().lower()
        if raw in ("mmff94", "mmff"):
            return cls("mmff94")
        if raw in ("gfn2", "gfn2-xtb", "xtb"):
            return cls("gfn2")
        method, slash, basis = raw.partition("/")
        if not slash or not method or not basis:
            raise ConfigError(f"level {text!r}: write METHOD/BASIS (e.g. 'pbe-d3bj/def2-svp'), or 'gfn2' or 'mmff94'")
        if method in ("hf", "rhf"):
            return cls("hf", basis)
        if method in ("rimp2", "ri-mp2", "mp2"):
            return cls("rimp2", basis)
        for suffix, scheme in DISPERSION.items():
            if method.endswith("-" + suffix):
                return cls("dft", basis, method[: -len(suffix) - 1], scheme)
        return cls("dft", basis, method)

    @property
    def label(self) -> str:
        """The level as a chemist writes it; `Level.parse(level.label) == level`."""
        if self.method == "mmff94":
            return "MMFF94"
        if self.method == "gfn2":
            return "GFN2-xTB"
        name = {"hf": "HF", "rimp2": "RI-MP2"}.get(self.method, (self.functional or "").upper())
        d = {"d3bj": "-D3BJ", "mbd": "-MBD"}.get(self.dispersion or "", "")
        return f"{name}{d}/{self.basis}"

    @property
    def engines(self) -> tuple[str, ...]:
        return {"mmff94": ("rdkit",), "gfn2": ("xtb",)}.get(self.method, ("ferric",))

    def settings(self) -> dict:
        """What names this level in a record and in a stage key."""
        out: dict = {"level": self.label, "method": self.method}
        for k in ("functional", "dispersion", "basis"):
            if getattr(self, k) is not None:
                out[k] = getattr(self, k)
        if self.method == "rimp2":
            out["auxbasis"] = self.auxbasis
        if self.engines == ("ferric",):
            out["scf"] = dict(SCF)
        if self.method == "dft":
            out["grid"] = GRID
        return out

    @property
    def slug(self) -> str:
        """The label as a stage name may spell it."""
        return re.sub(r"[^a-z0-9.-]+", "-", self.label.lower().replace("/", ".")).strip("-")

    @property
    def undispersed(self) -> Level:
        """The level whose SCF this one's energy is built on: D3(BJ) is a sum over atom pairs added afterwards, so
        `pbe` and `pbe-d3bj` share theirs. MBD follows the density and is its own calculation."""
        return dataclasses.replace(self, dispersion=None) if self.dispersion == "d3bj" else self

    @property
    def auxbasis(self) -> str:
        return f"{self.basis}-rifit"

    def check(self) -> None:
        """ConfigError when this install cannot run the level: no xtb, or a basis or functional ferric lacks."""
        if self.method == "mmff94":
            return
        if self.method == "gfn2":
            from ..tiers import XTB_MISSING_MESSAGE, xtb_path

            if xtb_path() is None:
                raise ConfigError(f"level {self.label}: {XTB_MISSING_MESSAGE}")
            return
        why = _ferric_refusal(self)
        if why is not None:
            raise ConfigError(f"level {self.label}: {why}")


@functools.lru_cache(maxsize=None)
def _ferric_refusal(level: Level) -> str | None:
    """Ask ferric itself, on H2: the bundled basis sets, the functional names and the dispersion parameters are
    ferric's to know, and a copy of the lists here would go stale. One H2 calculation takes milliseconds."""
    import ferric

    try:
        ferric.BasisSet.bundled(level.basis)
        if level.method == "rimp2":
            ferric.BasisSet.bundled(level.auxbasis)
    except Exception as e:  # noqa: BLE001 - whatever ferric raises for a basis it lacks is the reason
        return str(e).split(" (known:")[0]
    if level.method != "dft":
        return None
    h2 = Geometry.of(("H", "H"), [[0, 0, 0], [0, 0, 0.74]])
    try:
        probe = Level("dft", "sto-3g", level.functional, level.dispersion)
        _energy(probe, h2, "H2 probe")
    except CalculationError as e:
        return f"ferric cannot run it: {e}"
    return None


def _molecule(geom: Geometry, label: str):
    import ferric

    return ferric.Molecule.from_xyz_string(geom.xyz(label), charge=geom.charge)


def _energy(level: Level, geom: Geometry, label: str) -> dict:
    """One energy at a fixed geometry: `{"energy_hartree", "iterations"}`."""
    if level.method == "gfn2":
        from ..tiers import xtb_singlepoint

        try:
            return {"energy_hartree": xtb_singlepoint(geom.symbols, geom.coords, geom.charge), "iterations": None}
        except RuntimeError as e:
            raise CalculationError(f"{label}: {e}") from e
    if level.method == "mmff94":
        raise CalculationError(f"{label}: MMFF94 needs bonds, so it runs only on a molecule given as SMILES")
    import ferric

    mol, bs = _molecule(geom, label), ferric.BasisSet.bundled(level.basis)
    try:
        if level.method == "hf":
            res = ferric.run_rhf(mol, bs, **SCF)
            energy = res.energy
        elif level.method == "dft":
            res = ferric.run_dft(mol, bs, level.functional, dispersion=level.dispersion, grid_prune=GRID, **SCF)
            energy = res.energy
        else:
            aux = ferric.BasisSet.bundled(level.auxbasis)
            out = ferric.run_rimp2(mol, bs, aux, scf_energy_conv=SCF["energy_conv"], scf_density_conv=1e-7)
            res, energy = None, out.total_energy  # an unconverged reference raises
    except Exception as e:  # noqa: BLE001 - every engine error is this calculation's failure, named
        raise CalculationError(f"{label}: {type(e).__name__}: {e}") from e
    if res is not None and not res.converged:
        raise CalculationError(f"{label}: the SCF did not converge in {res.iterations} iterations")
    if not math.isfinite(energy):
        raise CalculationError(f"{label}: the energy is {energy}")
    return {"energy_hartree": float(energy), "iterations": None if res is None else int(res.iterations)}


def _optimize(level: Level, geom: Geometry, label: str, max_steps: int, mol) -> dict:
    if level.method == "mmff94":
        return _optimize_mmff94(geom, label, max_steps, mol)
    if level.method == "gfn2":
        return _optimize_gfn2(geom, label, max_steps)
    import ferric

    kw: dict = {"max_steps": max_steps}
    if level.method == "dft":
        kw |= {"xc": level.functional, "dispersion": level.dispersion}
    elif level.method == "rimp2":
        kw |= {"method": "rimp2", "auxbasis": level.auxbasis}
    try:
        res = ferric.run_optimize(_molecule(geom, label), level.basis, **kw)
    except Exception as e:  # noqa: BLE001 - as `_energy`: named, never a traceback
        raise CalculationError(f"{label}: {type(e).__name__}: {e}") from e
    if not res.converged:
        raise CalculationError(f"{label}: the optimization did not converge in {max_steps} steps")
    m = res.mol()
    return {
        "symbols": list(m.symbols()),
        "coords": [list(r) for r in m.coords()],
        "energy_hartree": float(res.energy),
        "steps": int(res.steps),
    }


def _optimize_mmff94(geom: Geometry, label: str, max_steps: int, mol) -> dict:
    from rdkit import Chem
    from rdkit.Chem import AllChem
    from rdkit.Geometry import Point3D

    m = Chem.Mol(mol)
    m.RemoveAllConformers()
    conf = Chem.Conformer(m.GetNumAtoms())
    for i, xyz in enumerate(geom.coords):
        conf.SetAtomPosition(i, Point3D(*xyz))
    m.AddConformer(conf, assignId=True)
    props = AllChem.MMFFGetMoleculeProperties(m)
    if props is None:
        raise CalculationError(f"{label}: MMFF94 has no parameters for this molecule")
    ff = AllChem.MMFFGetMoleculeForceField(m, props)
    if ff.Minimize(maxIts=100 * max_steps):  # its steps are small and nearly free; it does not say how many it took
        raise CalculationError(f"{label}: the MMFF94 minimization did not converge")
    return {
        "symbols": list(geom.symbols),
        "coords": m.GetConformer().GetPositions().tolist(),
        "energy_hartree": ff.CalcEnergy() / HARTREE_TO_KCAL,
        "steps": None,
    }


def _optimize_gfn2(geom: Geometry, label: str, max_steps: int) -> dict:
    from ..tiers import XTB, _xtb_env

    with tempfile.TemporaryDirectory(prefix="smeltery-xtb-") as wd:
        (Path(wd) / "mol.xyz").write_text(geom.xyz(label), encoding="utf-8")
        argv = [XTB, "mol.xyz", "--gfn", "2", "--chrg", str(geom.charge), "--opt", "tight", "--cycles", str(max_steps)]
        try:
            proc = subprocess.run(argv, cwd=wd, env=_xtb_env(), capture_output=True, text=True, timeout=3600)
        except (OSError, subprocess.SubprocessError) as e:
            raise CalculationError(f"{label}: {type(e).__name__}: {e}") from e
        done = re.search(r"GEOMETRY OPTIMIZATION CONVERGED AFTER\s+(\d+)", proc.stdout)
        if proc.returncode != 0 or done is None:
            raise CalculationError(f"{label}: xtb did not converge the geometry: {proc.stderr.strip()[-200:]}")
        [out] = read_xyz(Path(wd) / "xtbopt.xyz", geom.charge)
    return {
        "symbols": list(out.symbols),
        "coords": [list(r) for r in out.coords],
        "energy_hartree": _energy(Level("gfn2"), out, label)["energy_hartree"],
        "steps": int(done.group(1)),
    }


def _force(level: Level, geom: Geometry, label: str) -> tuple[float, np.ndarray]:
    """Energy (Hartree) and gradient (Hartree/Angstrom) for a scan: ferric's own SCF defaults and grid, since
    a scan is a guess that later steps finish."""
    try:
        if level.method == "gfn2":
            from ..tiers import xtb_energy_gradient

            energy, grad = xtb_energy_gradient(geom.symbols, geom.coords, geom.charge)
            return float(energy), np.asarray(grad, dtype=float)
        import ferric

        mol, bs = _molecule(geom, label), ferric.BasisSet.bundled(level.basis)
        if level.method == "hf":
            res = ferric.run_rhf(mol, bs, with_gradient=True)
        else:
            res = ferric.run_dft(mol, bs, level.functional, with_gradient=True)
    except Exception as e:  # noqa: BLE001 - as `_energy`: named, never a traceback
        raise CalculationError(f"{label}: {type(e).__name__}: {e}") from e
    if not res.converged:
        raise CalculationError(f"{label}: the SCF did not converge in {res.iterations} iterations")
    return float(res.energy), np.asarray(res.gradient(), dtype=float) / BOHR


def _scan(level: Level, start: Geometry, end: Geometry, label: str, energy: float) -> dict:
    from . import scan

    n = 0

    def forces(x: np.ndarray) -> tuple[float, np.ndarray]:
        nonlocal n
        n += 1
        return _force(level, Geometry.of(start.symbols, x, start.charge), label)

    r = covalent_radii(start.symbols)
    reacting = sorted(bonds(start) ^ bonds(end))
    out = scan.scan(start.array, end.array, reacting, energy, forces, r[:, None] + r[None], SCAN_ROUNDS)
    return {
        "coords": out.guess.tolist(),
        "energy_hartree": out.energies[out.top],
        "images": [x.tolist() for x in out.images],
        "energies": out.energies,
        "gradients": n,
    }


def _internal(grad: np.ndarray, geom: Geometry) -> np.ndarray:
    """A gradient without what only turns or moves the whole molecule, judged as ferric's search judges a step: in
    mass-weighted coordinates, about the centre of mass."""
    from rdkit import Chem

    table = Chem.GetPeriodicTable()
    m = np.array([table.GetAtomicWeight(s) for s in geom.symbols])
    root = np.sqrt(m)[:, None]
    c = geom.array - (m[:, None] * geom.array).sum(0) / m.sum()
    rigid = [(root * np.tile(e, (len(m), 1))).ravel() for e in np.eye(3)]
    rigid += [(root * np.cross(e, c)).ravel() for e in np.eye(3)]
    u, s, _ = np.linalg.svd(np.array(rigid).T, full_matrices=False)
    u = u[:, s > 1e-6 * s[0]]  # a linear molecule turns two ways, not three
    g = (grad.reshape(-1, 3) / root).ravel()
    return (g - u @ (u.T @ g)).reshape(-1, 3) * root


def _saddle(level: Level, geom: Geometry, label: str, max_steps: int) -> dict:
    """ferric's saddle search, `SADDLE_LEG` steps at a time so that its second derivatives are renewed.

    ferric tests the whole gradient. A functional's energy on a finite grid changes a little when the molecule is
    turned, that part of the gradient has no step that removes it, and a search can stall just above the threshold at
    a finished geometry (formamide and water at B3LYP/6-31G(d,p): unmoved to 0.001 Angstrom over 30 steps, 2026-12-26).
    So a leg that ran out is measured again without that part, against the same thresholds."""
    import ferric

    steps, at = 0, geom
    while True:
        leg = min(SADDLE_LEG, max_steps - steps)
        try:
            res = ferric.run_saddle(
                _molecule(at, label), level.basis, xc=level.functional, hessian="auto", max_steps=leg
            )
        except Exception as e:  # noqa: BLE001 - as `_energy`: named, never a traceback
            raise CalculationError(f"{label}: {type(e).__name__}: {e}") from e
        steps += int(res.steps)
        at = Geometry.of(geom.symbols, res.coords, geom.charge)
        if res.converged:
            break
        g = _internal(_force(level, at, label)[1] * BOHR, at)
        if np.abs(g).max() < SADDLE_FORCE[0] and np.sqrt((g**2).mean()) < SADDLE_FORCE[1]:
            break
        if steps >= max_steps:
            raise CalculationError(f"{label}: the saddle search did not converge in {max_steps} steps")
    if res.n_imaginary != 1:
        raise CalculationError(
            f"{label}: the stationary point found has {res.n_imaginary} downhill directions; a transition state has one"
        )
    return {
        "coords": [list(r) for r in at.coords],
        "energy_hartree": float(res.energy),
        "steps": steps,
        "mode": [float(v) for v in np.asarray(res.imaginary_mode, dtype=float).ravel()],
    }


def _downhill(level: Level, geom: Geometry, label: str, mode: list[float], max_steps: int) -> dict:
    import ferric

    try:
        res = ferric.run_irc(_molecule(geom, label), level.basis, mode, xc=level.functional, max_steps=max_steps)
    except Exception as e:  # noqa: BLE001 - as `_energy`: named, never a traceback
        raise CalculationError(f"{label}: {type(e).__name__}: {e}") from e
    ends = [
        {"coords": [[float(v) for v in r] for r in b.coords], "energy_hartree": float(b.energy), "steps": int(b.steps)}
        for b in (res.forward, res.reverse)
    ]
    return {"energy_hartree": float(res.saddle_energy), "ends": ends}


def _d3bj(level: Level, geom: Geometry, label: str) -> float:
    import ferric

    try:
        return float(ferric.d3bj_energy(_molecule(geom, label), level.functional))
    except Exception as e:  # noqa: BLE001 - as `_energy`: named, never a traceback
        raise CalculationError(f"{label}: {type(e).__name__}: {e}") from e


@dataclass
class Calculator:
    """Runs calculations for one workflow: through the stage store when the run has one, and logged either way."""

    stages: object | None = None
    #: One row per calculation, in order: OUT/calcs.jsonl.
    log: list[dict] = field(default_factory=list)
    #: `(stage, level label)` of every kind of calculation asked for, in first-use order: the record's `blocks`.
    asked: dict[tuple[str, str], dict] = field(default_factory=dict)
    _energies: dict[tuple[Level, Geometry], float | CalculationError] = field(default_factory=dict)

    def item(self, stage: str, task: str, level: Level, geom: Geometry, label: str, extra: dict, run: Callable) -> dict:
        """One calculation. `extra` is every setting beyond the level that moves the answer (a step limit, a second
        geometry's digest): it is part of the key. Raises `CalculationError`; a failure is logged and never stored."""
        self.asked.setdefault((stage, level.label), {"stage": stage, "task": task, "engines": list(level.engines)})
        row = {"stage": stage, "label": label, "level": level.label, "task": task}
        t0 = time.perf_counter()

        def timed() -> dict:
            out = run()
            return {**out, "seconds": time.perf_counter() - t0}

        try:
            if self.stages is None:
                out, reused = timed(), False
            else:
                settings = {**level.settings(), **extra}
                out = self.stages.measure_item(  # ty: ignore[unresolved-attribute]
                    stage, f"{label} {level.label}", geom.digest, settings, timed, engine_names=level.engines, task=task
                )
                reused = bool(self.stages.entries[-1].get("reused"))  # ty: ignore[unresolved-attribute]
        except CalculationError as e:
            self.log.append({**row, "ok": False, "error": str(e), "seconds": time.perf_counter() - t0})
            raise
        self.log.append(
            {
                **row,
                "ok": True,
                "reused": reused,
                "energy_hartree": out.get("energy_hartree"),
                "seconds": out["seconds"],
            }
        )
        return out

    def energy(self, level: Level, geom: Geometry, label: str) -> float:
        """The total energy at a fixed geometry, Hartree. A level asked for twice in one run is computed once, and a
        D3(BJ) level adds its pair term to the undispersed level's energy (`Level.undispersed`)."""
        base = level.undispersed
        key = (base, geom)
        if key not in self._energies:
            try:
                run = functools.partial(_energy, base, geom, label)
                got = self.item("energy", "single_point", base, geom, label, {}, run)
                self._energies[key] = float(got["energy_hartree"])
            except CalculationError as e:
                self._energies[key] = e
        known = self._energies[key]
        if isinstance(known, CalculationError):
            raise known
        return known if base == level else known + _d3bj(level, geom, label)

    def optimize(self, level: Level, geom: Geometry, label: str, max_steps: int, mol=None) -> dict:
        """Relax a geometry: `{"symbols", "coords", "energy_hartree", "steps"}` (steps None where the engine does not
        say). `mol` is the RDKit molecule with its
        hydrogens, in the geometry's atom order; only MMFF94 reads it. Raises `CalculationError` when it stops short:
        a geometry that is not a minimum is not the answer to this question."""
        extra: dict = {"max_steps": max_steps}
        if level.method == "mmff94":
            from rdkit import Chem

            extra["smiles"] = Chem.MolToSmiles(mol)
        run = functools.partial(_optimize, level, geom, label, max_steps, mol)
        return self.item("optimize", "geometry_optimization", level, geom, label, extra, run)

    def scan(self, level: Level, start: Geometry, end: Geometry, energy: float, label: str) -> dict:
        """Drive the bonds that differ from `start` (a minimum, at `energy`) to `end`, everything else relaxing
        (`workflows.scan`): `{"coords" of the highest point, "images", "energies", "gradients"}`. A guess, never a
        barrier."""
        extra = {"end": end.digest, "energy": energy}
        run = functools.partial(_scan, level, start, end, label, energy)
        return self.item("scan", "reaction_path", level, start, label, extra, run)

    def saddle(self, level: Level, geom: Geometry, label: str, max_steps: int) -> dict:
        """The transition state near `geom`: `{"coords", "energy_hartree", "steps", "mode"}`. Raises unless the search
        converged on a point with exactly one downhill direction."""
        run = functools.partial(_saddle, level, geom, label, max_steps)
        return self.item("saddle", "transition_state", level, geom, label, {"max_steps": max_steps}, run)

    def downhill(self, level: Level, geom: Geometry, mode: list[float], label: str, max_steps: int) -> dict:
        """`max_steps` of the intrinsic reaction coordinate down each side of a transition state: `{"ends": [{"coords",
        "energy_hartree", "steps"}, ...]}`. The ends are on the way to a minimum, not at it: optimize them."""
        extra = {"mode": mode, "max_steps": max_steps}
        run = functools.partial(_downhill, level, geom, label, mode, max_steps)
        return self.item("downhill", "reaction_path", level, geom, label, extra, run)

    @property
    def engine_names(self) -> tuple[str, ...]:
        return tuple(sorted({e for b in self.asked.values() for e in b["engines"]}))
