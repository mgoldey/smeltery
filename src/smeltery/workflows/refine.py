"""`[refine]`: optimize a molecule's geometries with one method after another, each dearer than the last.

    campaign = "glycine-conformers"

    [molecules]
    glycine = "NCC(=O)O"

    [refine]
    levels = ["mmff94", "hf/def2-svp", "pbe-d3bj/def2-tzvp"]
    conformers = 30          # embedded per molecule, before the first level
    window = [15.0, 8.0]     # kcal/mol: what each level but the last passes on

Every level starts from the geometries the level before it left, so the expensive one takes few steps from a good
start and only on what the cheap ones could not rule out. After each level, a molecule's geometries are

1. checked: one that did not converge, or whose bonds are no longer the molecule's, is dropped and named;
2. deduplicated: two geometries whose interatomic distances agree are one conformer (mirror images included, which
   have the same energy), and the lower one is kept;
3. cut: whatever lies more than the level's `window` above the lowest is dropped, then all but the best `keep`.

The last level's geometries are the answer, ranked by its energy.

**What the ladder can get wrong** is dropping, at a cheap level, the geometry the last level would have liked best.
Nothing after the cut can see that. What can be seen is how high the winners stood at the cheaper levels, so the
record keeps each survivor's height at every level, and says so when one came within a quarter of a window of being
dropped.

`[refine] start` takes an XYZ file of geometries of one molecule instead of `[molecules]`. MMFF94 needs bonds, so it
is refused there.

A density-functional level's energy is a single point on the pinned grid (`levels.GRID`) at the optimized geometry:
ferric's optimizer takes no grid of its own, and its default is too coarse to order conformers.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from ..config import ConfigError, StageError
from ..model import HARTREE_TO_KCAL
from ..record import file_sha256
from . import check_keys, input_file, metric, positive, positive_int, stage_row
from .benchmark_set import parse_levels
from .levels import CalculationError, Calculator, Geometry, Level, closed_shell_problem, read_xyz

SECTION = "refine"
TABLES = (SECTION, "molecules")
INPUTS = ((SECTION, "start"),)
KEYS = ("levels", "conformers", "window", "keep", "max_steps", "seed", "start", "charge")
CONFORMERS, WINDOW, MAX_STEPS, SEED = 20, 10.0, 200, 0xF00D
#: Two geometries are one conformer when no sorted interatomic distance differs by more than this (Angstrom)...
#: Two optimizations into one shallow minimum of 2-aminoethanol stopped 0.13 apart at PBE-D3BJ/def2-SVP, 0.01 kcal/mol
#: from each other; its closest pair of different conformers differs by 0.42 (measured 2026-12-26).
SAME_DISTANCE = 0.25
#: ...and their energies by no more than this (kcal/mol).
SAME_ENERGY = 0.1


def validate(cfg: dict) -> None:
    sec = cfg[SECTION]
    check_keys(SECTION, sec, KEYS)
    if ("molecules" in cfg) == ("start" in sec):
        raise ConfigError(f"[{SECTION}] refines either [molecules] (name = SMILES) or `start` (an XYZ file); give one")
    levels = parse_levels(SECTION, "levels", sec.get("levels"))
    for level in levels[1:] if "molecules" in cfg else levels:
        if level.method == "mmff94":
            where = "only the first level can be" if "molecules" in cfg else "a `start` file holds no bonds for"
            raise ConfigError(f"[{SECTION}] {where} MMFF94")
    windows(sec, len(levels))
    for key in ("conformers", "keep", "max_steps"):
        if key in sec:
            positive_int(SECTION, key, sec[key])
    for key in ("seed", "charge"):
        if key in sec and (isinstance(sec[key], bool) or not isinstance(sec[key], int)):
            raise ConfigError(f"[{SECTION}] {key} must be a whole number, got {sec[key]!r}")
    if "molecules" in cfg:
        if unused := [k for k in ("charge",) if k in sec]:
            raise ConfigError(f"[{SECTION}] {unused[0]} belongs to `start`; a SMILES string carries its own charge")
        if not cfg["molecules"]:
            raise ConfigError("[molecules] is empty: write name = SMILES")
        for name, smiles in cfg["molecules"].items():
            _mol(name, smiles)
    elif unused := [k for k in ("conformers", "seed") if k in sec]:
        raise ConfigError(f"[{SECTION}] {unused[0]} embeds conformers from a SMILES string; `start` brings its own")


def windows(sec: dict, n_levels: int) -> list[float]:
    """The window after each level but the last: one number for all of them, or a list."""
    value = sec.get("window", WINDOW)
    if isinstance(value, list):
        if len(value) != n_levels - 1:
            raise ConfigError(
                f"[{SECTION}] window lists {len(value)} values; {n_levels} levels pass geometries on "
                f"{n_levels - 1} times"
            )
        return [positive(SECTION, "window", v) for v in value]
    return [positive(SECTION, "window", value)] * (n_levels - 1)


def _mol(name: str, smiles: object):
    from rdkit import Chem

    mol = Chem.MolFromSmiles(smiles) if isinstance(smiles, str) else None
    if mol is None or not mol.GetNumAtoms():
        raise ConfigError(f"[molecules] {name}: unparseable SMILES {smiles!r}")
    mol = Chem.AddHs(mol)
    if len(Chem.GetMolFrags(mol)) > 1:
        raise ConfigError(f"[molecules] {name}: {smiles!r} is more than one molecule; use `start` for a complex")
    odd = sum(a.GetAtomicNum() for a in mol.GetAtoms()) - Chem.GetFormalCharge(mol)
    if odd % 2 or any(a.GetNumRadicalElectrons() for a in mol.GetAtoms()):
        raise ConfigError(f"[molecules] {name}: {smiles!r} is open-shell; these workflows are closed-shell")
    return mol


def bonds(geom: Geometry) -> frozenset[tuple[int, int]]:
    """Which atoms are bonded, read from the distances: closer than 1.25 times the sum of their covalent radii."""
    from rdkit import Chem

    table = Chem.GetPeriodicTable()
    r = np.array([table.GetRcovalent(s) for s in geom.symbols])
    x = geom.array
    d = np.linalg.norm(x[:, None] - x[None], axis=-1)
    i, j = np.nonzero(np.triu(d < 1.25 * (r[:, None] + r[None]), 1))
    return frozenset(zip(i.tolist(), j.tolist(), strict=True))


def shape(geom: Geometry) -> np.ndarray:
    """The interatomic distances, sorted within each pair of elements: the same for any numbering of like atoms, any
    placement in space, and a mirror image."""
    x = geom.array
    by: dict[tuple[str, str], list[float]] = {}
    for i in range(len(x)):
        for j in range(i):
            pair = tuple(sorted((geom.symbols[i], geom.symbols[j])))
            by.setdefault(pair, []).append(float(np.linalg.norm(x[i] - x[j])))  # ty: ignore[invalid-argument-type]
    return np.concatenate([np.sort(by[k]) for k in sorted(by)]) if by else np.zeros(0)


def rmsd(a: Geometry, b: Geometry) -> float:
    """How far the atoms moved between two geometries of one molecule, after superposing them (Angstrom)."""
    x, y = a.array - a.array.mean(0), b.array - b.array.mean(0)
    u, _, vt = np.linalg.svd(x.T @ y)
    u[:, -1] *= np.sign(np.linalg.det(u @ vt))
    return float(np.sqrt(((x @ (u @ vt) - y) ** 2).sum() / len(x)))


@dataclass
class Conformer:
    name: str
    geometry: Geometry
    energy: float = 0.0  # Hartree, at the level that made this geometry
    #: `{level label: kcal/mol above the lowest at that level}`, for every level it has been through.
    heights: dict[str, float] = field(default_factory=dict)
    steps: int | None = None
    moved: float = 0.0


@dataclass
class RefinePlan:
    levels: list[Level]
    windows: list[float]
    keep: int | None
    max_steps: int
    conformers: int
    seed: int
    molecules_: dict[str, str] = field(default_factory=dict)
    start: list[Geometry] = field(default_factory=list)
    start_file: dict | None = None

    planned = None  # each level's work depends on what the one before it kept

    @property
    def molecules(self) -> int:
        return len(self.molecules_) or 1

    @property
    def inputs(self) -> dict:
        sec: dict = {"window": self.windows, "keep": self.keep}
        if self.molecules_:
            sec |= {"molecules": self.molecules_, "conformers": self.conformers, "seed": self.seed}
        else:
            sec["start"] = self.start_file
        return {SECTION: sec}

    @property
    def tiers(self) -> list[dict]:
        extra = {"task": "geometry_optimization", "max_steps": self.max_steps}
        return [{"name": "optimize", **extra, **lv.settings()} for lv in self.levels]

    def describe(self) -> str:
        what = (
            f"{self.conformers} conformers each of {', '.join(self.molecules_)}"
            if self.molecules_
            else f"{len(self.start)} geometries of {self.start[0].formula}"
        )
        return f"{what}, optimized at {' then '.join(lv.label for lv in self.levels)}"

    def run(self, calc: Calculator) -> dict:
        sources = self.molecules_ or {"start": None}
        blocks, funnel, files = {}, [], {}
        rows: dict[str, list] = {lv.label: [0, 0, 0.0] for lv in self.levels}
        for name, smiles in sources.items():
            block, final = self._molecule(calc, name, smiles)
            blocks[name] = block
            for s in block["stages"]:
                got = rows[s["level"]]
                got[0] += s["in"]
                got[1] += s["kept"]
                got[2] += s["seconds"]
            files[f"{_safe(name)}.xyz"] = "".join(
                c.geometry.xyz(f"{c.name} {self.levels[-1].label} {c.energy:.8f} Ha +{_top(c):.2f} kcal/mol")
                for c in final
            )
        for lv in self.levels:
            n_in, n_out, seconds = rows[lv.label]
            funnel.append(stage_row(f"optimize-{lv.slug}", "optimize", n_in, n_out, seconds))
        last = self.levels[-1].label
        return {
            "answer": " ".join(_sentence(n, b, [lv.label for lv in self.levels]) for n, b in blocks.items()),
            "funnel": funnel,
            "metrics": [
                m
                for n, b in blocks.items()
                for m in (
                    metric(
                        "refine.lowest_energy", b["conformers"][0]["energy_hartree"], "hartree", molecule=n, level=last
                    ),
                    metric("refine.conformers", len(b["conformers"]), None, molecule=n, level=last),
                )
            ],
            SECTION: {"levels": [lv.label for lv in self.levels], "windows": self.windows, "molecules": blocks},
            "files": files,
        }

    def _molecule(self, calc: Calculator, name: str, smiles: str | None) -> tuple[dict, list[Conformer]]:
        mol = None if smiles is None else _mol(name, smiles)
        if mol is None:
            pool = [Conformer(f"{i + 1}", g) for i, g in enumerate(self.start)]
            want = bonds(self.start[0])
        else:
            pool = [Conformer(f"{i + 1}", g) for i, g in enumerate(embed(mol, self.conformers, self.seed, name))]
            want = frozenset(
                (min(b.GetBeginAtomIdx(), b.GetEndAtomIdx()), max(b.GetBeginAtomIdx(), b.GetEndAtomIdx()))
                for b in mol.GetBonds()
            )
        stages = []
        for k, level in enumerate(self.levels):
            window = self.windows[k] if k < len(self.windows) else None
            t0, n_in, dropped = time.perf_counter(), len(pool), []
            done = []
            for c in pool:
                got = self._optimize(calc, level, c, f"{name} {c.name}", mol, dropped)
                if got is not None and bonds(got.geometry) != want:
                    dropped.append({"conformer": c.name, "why": "its bonds changed: it is no longer this molecule"})
                elif got is not None:
                    done.append(got)
            if not done:
                raise StageError(
                    f"[{SECTION}] {name}: nothing survived {level.label}; the first: {dropped[0]['why']}", stage=SECTION
                )
            pool = _select(done, level.label, window, self.keep if window is not None else None, dropped)
            stages.append(
                {
                    "level": level.label,
                    "in": n_in,
                    "kept": len(pool),
                    "window": window,
                    "steps": [c.steps for c in done],
                    "moved_angstrom": [round(c.moved, 4) for c in done],
                    "dropped": dropped,
                    "seconds": time.perf_counter() - t0,
                }
            )
        close = [
            {"conformer": c.name, "level": lv.label, "height": c.heights[lv.label], "window": w}
            for c in pool
            for lv, w in zip(self.levels, self.windows)
            if c.heights[lv.label] > 0.75 * w
        ]
        rows = [
            {
                "conformer": c.name,
                "energy_hartree": c.energy,
                "height": _top(c),
                "heights": c.heights,
                "geometry": {"symbols": c.geometry.symbols, "coords": c.geometry.coords, "charge": c.geometry.charge},
            }
            for c in pool
        ]
        return {"smiles": smiles, "stages": stages, "conformers": rows, "nearly_dropped": close}, pool

    def _optimize(self, calc, level: Level, c: Conformer, label: str, mol, dropped: list[dict]) -> Conformer | None:
        try:
            out = calc.optimize(level, c.geometry, label, self.max_steps, mol)
            geom = Geometry.of(out["symbols"], out["coords"], c.geometry.charge)
            energy = calc.energy(level, geom, label) if level.method == "dft" else float(out["energy_hartree"])
        except CalculationError as e:
            dropped.append({"conformer": c.name, "why": str(e)})
            return None
        return Conformer(c.name, geom, energy, dict(c.heights), out["steps"], rmsd(c.geometry, geom))


def _top(c: Conformer) -> float:
    return list(c.heights.values())[-1]


def _select(done: list[Conformer], label: str, window: float | None, keep: int | None, dropped: list[dict]) -> list:
    """Rules 2 and 3 of the module docstring; each drop is added to `dropped` with its reason."""
    done = sorted(done, key=lambda c: c.energy)
    kept: list[Conformer] = []
    for c in done:
        c.heights[label] = (c.energy - done[0].energy) * HARTREE_TO_KCAL
        twin = next((k for k in kept if _same(k, c, label)), None)
        if twin is not None:
            for lv, h in c.heights.items():  # one conformer, found twice: it stood as high as the better of the two
                twin.heights[lv] = min(twin.heights[lv], h)
            dropped.append({"conformer": c.name, "why": f"the same conformer as {twin.name}"})
        elif window is not None and c.heights[label] > window:
            dropped.append(
                {"conformer": c.name, "why": f"{c.heights[label]:.1f} kcal/mol up, past the {window:g} window"}
            )
        elif keep is not None and len(kept) >= keep:
            dropped.append({"conformer": c.name, "why": f"past the best {keep}"})
        else:
            kept.append(c)
    return kept


def _same(a: Conformer, b: Conformer, label: str) -> bool:
    if abs(a.heights[label] - b.heights[label]) > SAME_ENERGY:
        return False
    return bool(np.max(np.abs(shape(a.geometry) - shape(b.geometry)), initial=0.0) < SAME_DISTANCE)


def embed(mol, n: int, seed: int, name: str) -> list[Geometry]:
    """`n` conformers of a molecule with its hydrogens (RDKit ETKDG), unoptimized."""
    from rdkit import Chem
    from rdkit.Chem import AllChem

    params = AllChem.ETKDGv3()
    params.randomSeed = seed
    m = Chem.Mol(mol)
    ids = list(AllChem.EmbedMultipleConfs(m, n, params))
    if not ids:
        raise StageError(f"[{SECTION}] {name}: RDKit could not embed a conformer", stage=SECTION)
    symbols, charge = [a.GetSymbol() for a in m.GetAtoms()], Chem.GetFormalCharge(m)
    return [Geometry.of(symbols, m.GetConformer(i).GetPositions(), charge) for i in ids]


def _safe(name: str) -> str:
    import re

    return re.sub(r"[^A-Za-z0-9._-]", "_", name)


def _sentence(name: str, block: dict, levels: list[str]) -> str:
    rows, first = block["conformers"], levels[0]
    n = len(rows)
    text = f"{name}: {block['stages'][0]['in']} geometries came down to {n} at {levels[-1]}."
    best = rows[0]
    if len(levels) > 1:
        h = best["heights"][first]
        text += (
            f" The lowest was also the lowest at {first}."
            if h < SAME_ENERGY
            else f" The lowest stood {h:.1f} kcal/mol up at {first}, so {first} alone would have picked another."
        )
    if block["nearly_dropped"]:
        c = block["nearly_dropped"][0]
        text += (
            f" Conformer {c['conformer']} was {c['height']:.1f} kcal/mol up at {c['level']}, close to the "
            f"{c['window']:g} window: a wider one may bring more."
        )
    return text


def build(cfg: dict) -> RefinePlan:
    sec = cfg[SECTION]
    levels = parse_levels(SECTION, "levels", sec["levels"])
    for level in levels:
        level.check()
    plan = RefinePlan(
        levels,
        windows(sec, len(levels)),
        sec.get("keep"),
        sec.get("max_steps", MAX_STEPS),
        sec.get("conformers", CONFORMERS),
        sec.get("seed", SEED),
        dict(cfg.get("molecules") or {}),
    )
    if "start" in sec:
        path = input_file(cfg, SECTION, "start")
        plan.start = read_xyz(path, sec.get("charge", 0))
        for i, g in enumerate(plan.start):
            if g.symbols != plan.start[0].symbols:
                raise ConfigError(
                    f"[{SECTION}] start: geometry {i + 1} does not have the first one's atoms in its order"
                )
            if bonds(g) != bonds(plan.start[0]):
                raise ConfigError(f"[{SECTION}] start: geometry {i + 1} is bonded differently from the first")
        if why := closed_shell_problem(plan.start[0]):
            raise ConfigError(f"[{SECTION}] start: {why}")
        plan.start_file = {"name": Path(path).name, "sha256": file_sha256(path), "charge": plan.start[0].charge}
    return plan


def format_results(results: dict) -> str:
    r = results[SECTION]
    lines = []
    for name, b in r["molecules"].items():
        lines.append(f"{name}")
        for s in b["stages"]:
            steps = "      " if None in s["steps"] else f"{sum(s['steps']) / len(s['steps']):5.1f} steps, "
            moved = sum(s["moved_angstrom"]) / len(s["moved_angstrom"])
            lines.append(
                f"  {s['level']:24s} {s['in']:3d} in, {s['kept']:3d} kept   {steps}{moved:.2f} A moved on "
                f"average, {s['seconds']:.1f} s"
            )
            lost = [d for d in s["dropped"] if "same conformer" not in d["why"] and "window" not in d["why"]]
            lines += [f"    lost {d['conformer']}: {d['why']}" for d in lost]
        lines.append("")
        w = max(len(x) for x in r["levels"])
        lines.append("  kcal/mol above the lowest at each level:")
        lines.append("  conformer  " + "  ".join(f"{x:>{w}s}" for x in r["levels"]))
        for c in b["conformers"]:
            lines.append(f"  {c['conformer']:>9s}  " + "  ".join(f"{c['heights'][x]:{w}.2f}" for x in r["levels"]))
        lines.append("")
    lines.append(f"geometries: {', '.join(results['files'])}")
    return "\n".join(lines)
