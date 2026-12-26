"""`[reaction]`: the transition state between a reactant and a product, the barrier, and what a catalyst does to it.

    campaign = "proton-relay"

    [reaction]
    reactant = "reactant.xyz"          # the same atoms in the same order in both
    product = "product.xyz"
    search = "hf/sto-3g"               # cheap: finds the neighbourhood of the transition state
    level = "b3lyp/6-31g(d,p)"         # finds the transition state itself, and the barrier

    [catalyst]                         # optional: the same reaction with the catalyst there
    name = "water"
    molecule = "water.xyz"
    reactant = "reactant-water.xyz"
    product = "product-water.xyz"

Each path is found the way it is by hand:

1. optimize both ends at `search`, and drive the bonds that change from one end's lengths to the other's in small
   steps, everything else relaxing (`scan`);
2. from the highest point, climb to the transition state at `search`, then at `level` (one downhill direction, or it is
   refused);
3. walk downhill from it both ways, and optimize where that ends up.

**Step 3 is what makes it this reaction's transition state.** A saddle point is easy to find and easy to mistake: it
can belong to a methyl group turning. So the two geometries downhill of it must be bonded, atom for atom, as the given
reactant and product are, and be the same isomers. If they are not, the run fails and says what it found.

With a catalyst, two more things are checked before anything runs: the catalysed ends hold exactly the reactant (or
product) plus the catalyst, so the catalyst is given back; and the barrier is reported twice, from the reactant held
by the catalyst and from the two apart. Whichever is higher is what has to be climbed: the first misses the cost of
bringing the two together when they do not attract, the second hides how deep they sit when they do.

**Limits.** The transition state found joins the two ends given; ends drawn in other shapes can lead over a lower one.
One elementary step: a mechanism with an intermediate is one run per step. Closed-shell. The energies are
electronic: no zero-point energy, temperature or entropy, which costs a catalysed path that ties up a second molecule.
`level` and `search` take Hartree-Fock or a density functional without dispersion (what ferric's saddle search has);
`energies` adds single points at any level on the geometries found.
"""

from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from ..config import ConfigError, StageError
from ..model import HARTREE_TO_KCAL
from ..record import file_sha256
from . import check_keys, input_file, metric, positive_int, stage_row
from .benchmark_set import parse_levels
from .levels import (
    CalculationError,
    Calculator,
    Geometry,
    Level,
    bonds,
    closed_shell_problem,
    isomer,
    molecules,
    read_xyz,
)

SECTION = "reaction"
CATALYST = "catalyst"
TABLES = (SECTION, CATALYST)
INPUTS = (
    (SECTION, "reactant"),
    (SECTION, "product"),
    (CATALYST, "molecule"),
    (CATALYST, "reactant"),
    (CATALYST, "product"),
)
KEYS = ("reactant", "product", "charge", "search", "level", "energies", "max_steps", "downhill")
CATALYST_KEYS = ("name", "molecule", "reactant", "product", "charge")
SEARCH, MAX_STEPS, DOWNHILL = "hf/sto-3g", 100, 25
#: Two energies of one geometry are the same minimum within this (kcal/mol).
SAME = 0.1


def validate(cfg: dict) -> None:
    sec = cfg.get(SECTION)
    if sec is None:
        raise ConfigError(f"[{CATALYST}] is compared with the reaction without it: add [{SECTION}]")
    check_keys(SECTION, sec, KEYS)
    _need(SECTION, sec, ("reactant", "product", "level"))
    for key in ("level", "search"):
        level = Level.parse(sec.get(key, SEARCH))
        walkable = level.method == "hf" or (level.method == "dft" and level.dispersion is None)
        if not (walkable or (key == "search" and level.method == "gfn2")):
            also = ", or 'gfn2'" if key == "search" else "; put the better level in `energies`"
            raise ConfigError(
                f"[{SECTION}] {key} = {level.label}: ferric climbs to a transition state with Hartree-Fock or a "
                f"density functional without dispersion{also}"
            )
    if "energies" in sec:
        for level in parse_levels(SECTION, "energies", sec["energies"]):
            if level.method == "mmff94":
                raise ConfigError(f"[{SECTION}] energies: MMFF94 has no energy for a molecule with half-made bonds")
            if level == Level.parse(sec["level"]):
                raise ConfigError(f"[{SECTION}] energies: {level.label} is already `level`")
    for key in ("max_steps", "downhill"):
        if key in sec:
            positive_int(SECTION, key, sec[key])
    if CATALYST in cfg:
        check_keys(CATALYST, cfg[CATALYST], CATALYST_KEYS)
        _need(CATALYST, cfg[CATALYST], ("molecule", "reactant", "product"))
        if not isinstance(cfg[CATALYST].get("name", ""), str):
            raise ConfigError(f"[{CATALYST}] name must be text")
    for table in TABLES:
        charge = cfg.get(table, {}).get("charge", 0)
        if isinstance(charge, bool) or not isinstance(charge, int):
            raise ConfigError(f"[{table}] charge must be a whole number, got {charge!r}")


def _need(table: str, sec: dict, keys: tuple[str, ...]) -> None:
    for key in keys:
        if not isinstance(sec.get(key), str) or not sec[key]:
            raise ConfigError(f"[{table}] needs `{key}`")


def _read(cfg: dict, table: str, key: str, charge: int) -> tuple[Geometry, dict]:
    path = input_file(cfg, table, key)
    frames = read_xyz(path, charge)
    if len(frames) != 1:
        raise ConfigError(f"[{table}] {key}: {Path(path).name} holds {len(frames)} geometries; one is needed")
    if why := closed_shell_problem(frames[0]):
        raise ConfigError(f"[{table}] {key}: {why}")
    return frames[0], {"name": Path(path).name, "sha256": file_sha256(path), "charge": charge}


def _check_ends(table: str, a: Geometry, b: Geometry) -> None:
    if a.symbols != b.symbols:
        raise ConfigError(
            f"[{table}] reactant and product must list the same atoms in the same order: an atom is followed by its "
            f"place in the file ({a.formula} and {b.formula})"
        )
    if bonds(a) == bonds(b):
        raise ConfigError(
            f"[{table}] reactant and product have the same bonds, so nothing reacts; check that an atom which moves "
            "keeps its place in both files"
        )


@dataclass
class Path_:
    """One path to find."""

    name: str
    reactant: Geometry
    product: Geometry


@dataclass
class ReactionPlan:
    search: Level
    level: Level
    energies: list[Level]
    max_steps: int
    downhill: int
    paths: list[Path_]
    files: dict
    catalyst: Geometry | None = None
    catalyst_name: str = "the catalyst"

    planned = None  # a saddle that `search` cannot find is looked for once more at `level`

    @property
    def molecules(self) -> int:
        return len(self.paths)

    @property
    def inputs(self) -> dict:
        return {SECTION: self.files}

    @property
    def tiers(self) -> list[dict]:
        s, lv = self.search.settings(), self.level.settings()
        return [
            {"name": "scan", "task": "reaction_path", **s},
            {"name": "saddle", "task": "transition_state", "max_steps": self.max_steps, **lv},
            {"name": "downhill", "task": "reaction_path", "max_steps": self.downhill, **lv},
            *({"name": "energy", "task": "single_point", **e.settings()} for e in self.energies),
        ]

    def describe(self) -> str:
        with_it = f", with and without {self.catalyst_name}" if self.catalyst is not None else ""
        a, b = self.paths[0].reactant, self.paths[0].product
        return (
            f"the transition state of {_names(a)} -> {_names(b)}{with_it}: searched at {self.search.label}, found "
            f"at {self.level.label}"
        )

    def run(self, calc: Calculator) -> dict:
        found, funnel, files = {}, [], {}
        for p in self.paths:
            t0 = time.perf_counter()
            found[p.name], texts = self._path(calc, p)
            files |= texts
            funnel.append(stage_row(p.name, "path", 1, 1, time.perf_counter() - t0))
        block = {
            "search": self.search.label,
            "level": self.level.label,
            "energies": [e.label for e in self.energies],
            "paths": found,
        }
        if self.catalyst is not None:
            t0 = time.perf_counter()
            block[CATALYST] = self._compare(calc, found)
            funnel.append(stage_row("compare", "analysis", 2, 1, time.perf_counter() - t0))
        return {
            "answer": self._answer(block),
            "funnel": funnel,
            "metrics": list(self._metrics(block)),
            SECTION: block,
            "files": files,
        }

    def _path(self, calc: Calculator, p: Path_) -> tuple[dict, dict[str, str]]:
        ends = {}
        for side, geom in (("reactant", p.reactant), ("product", p.product)):
            ends[side] = self._relax(calc, self.search, geom, f"{p.name} {side}", bonds(geom))
        a, b = ends["reactant"], ends["product"]
        label = f"{p.name} transition state"
        scan = calc.scan(self.search, a[0], b[0], a[1], f"{p.name} scan")
        guess = Geometry.of(a[0].symbols, scan["coords"], a[0].charge)
        if self.search.method != "gfn2" and self.search != self.level:
            try:  # its second derivatives are cheap, and it leaves `level` a few steps
                got = calc.saddle(self.search, guess, label, self.max_steps)
                guess = Geometry.of(guess.symbols, got["coords"], guess.charge)
            except CalculationError:  # the cheap surface may have none here; the scan's own top is still a guess
                pass
        saddle = calc.saddle(self.level, guess, label, self.max_steps)
        ts = Geometry.of(guess.symbols, saddle["coords"], guess.charge)
        walk = calc.downhill(self.level, ts, saddle["mode"], f"{p.name} downhill", self.downhill)
        feet = []
        for k, end in enumerate(walk["ends"]):
            g = Geometry.of(ts.symbols, end["coords"], ts.charge)
            feet.append(self._relax(calc, self.level, g, f"{p.name} foot {k + 1}", None))
        want = [bonds(p.reactant), bonds(p.product)]
        got = [bonds(g) for g, _ in feet]
        if got == want[::-1]:
            feet, got = feet[::-1], got[::-1]
        if got != want:
            raise StageError(
                f"[{SECTION}] {p.name}: the transition state found joins {_names(feet[0][0])} and "
                f"{_names(feet[1][0])}, not {_names(p.reactant)} and {_names(p.product)} as given. The reaction may "
                "go through an intermediate (then give each step its own run), or the two ends may be too far apart",
                stage=SECTION,
            )
        minima = {
            side: self._relax(calc, self.level, ends[side][0], f"{p.name} {side}", want[k])
            for k, side in enumerate(("reactant", "product"))
        }
        for k, side in enumerate(("reactant", "product")):
            here, given = isomer(feet[k][0]), isomer(minima[side][0])
            if here is not None and given is not None and here != given:
                up = (feet[k][1] - minima[side][1]) * HARTREE_TO_KCAL
                raise StageError(
                    f"[{SECTION}] {p.name}: the transition state found leads to another isomer of the {side}, "
                    f"{abs(up):.1f} kcal/mol {'above' if up > 0 else 'below'} the one given: a double bond or a "
                    "stereocentre is the other way round. Check which hydrogen is which in the two files: two of them "
                    "swapped on one atom ask for a different reaction",
                    stage=SECTION,
                )
        points = {"reactant": minima["reactant"][0], "transition_state": ts, "product": minima["product"][0]}
        levels = [self.level, *self.energies]
        energy = {lv.label: {k: calc.energy(lv, g, f"{p.name} {k}") for k, g in points.items()} for lv in levels}
        main = energy[self.level.label]
        foot = {
            side: (calc.energy(self.level, feet[k][0], f"{p.name} foot {side}") - main[side]) * HARTREE_TO_KCAL
            for k, side in enumerate(("reactant", "product"))
        }
        block = {
            "barriers": {
                lv: {
                    "forward": (e["transition_state"] - e["reactant"]) * HARTREE_TO_KCAL,
                    "reverse": (e["transition_state"] - e["product"]) * HARTREE_TO_KCAL,
                    "reaction": (e["product"] - e["reactant"]) * HARTREE_TO_KCAL,
                }
                for lv, e in energy.items()
            },
            "energies_hartree": energy,
            "scan": {
                "above_reactant": [(e - a[1]) * HARTREE_TO_KCAL for e in scan["energies"]],
                "gradients": scan["gradients"],
            },
            "saddle_steps": saddle["steps"],
            # what the walk down found, against the minimum the given end relaxed to: 0 is the same shape
            "feet_above_given": foot,
            "distances": _changing(points, want),
            "geometries": {
                k: {"symbols": g.symbols, "coords": g.coords, "charge": g.charge} for k, g in points.items()
            },
        }
        e = main["reactant"]
        order = [
            ("reactant", points["reactant"], main["reactant"]),
            ("downhill of the transition state, reactant side", feet[0][0], foot["reactant"] / HARTREE_TO_KCAL + e),
            ("transition state", ts, main["transition_state"]),
            (
                "downhill of the transition state, product side",
                feet[1][0],
                foot["product"] / HARTREE_TO_KCAL + main["product"],
            ),
            ("product", points["product"], main["product"]),
        ]
        note = f"{self.level.label}, kcal/mol above the reactant"
        texts = {
            f"{p.name}-path.xyz": "".join(
                g.xyz(f"{what} {(x - e) * HARTREE_TO_KCAL:.2f} ({note})") for what, g, x in order
            ),
            f"{p.name}-transition-state.xyz": ts.xyz(f"transition state {main['transition_state']:.8f} Ha {note}"),
            f"{p.name}-scan.xyz": "".join(
                Geometry.of(ts.symbols, x, ts.charge).xyz(f"scan step {k} {h:.2f} ({self.search.label})")
                for k, (x, h) in enumerate(zip(scan["images"], block["scan"]["above_reactant"], strict=True))
            ),
        }
        return block, texts

    def _relax(self, calc: Calculator, level: Level, geom: Geometry, label: str, want) -> tuple[Geometry, float]:
        out = calc.optimize(level, geom, label, self.max_steps)
        got = Geometry.of(out["symbols"], out["coords"], geom.charge)
        if want is not None and bonds(got) != want:
            raise StageError(
                f"[{SECTION}] {label} is not a minimum at {level.label}: optimizing it changed its bonds, to "
                f"{_names(got)}",
                stage=SECTION,
            )
        return got, float(out["energy_hartree"])

    def _compare(self, calc: Calculator, found: dict) -> dict:
        assert self.catalyst is not None
        alone, _ = self._relax(calc, self.level, self.catalyst, "catalyst", bonds(self.catalyst))
        out = {}
        for lv in [self.level, *self.energies]:
            bare = found["uncatalysed"]["energies_hartree"][lv.label]
            cat = found["catalysed"]["energies_hartree"][lv.label]
            apart = bare["reactant"] + calc.energy(lv, alone, "catalyst")
            out[lv.label] = {
                "uncatalysed": (bare["transition_state"] - bare["reactant"]) * HARTREE_TO_KCAL,
                "from_complex": (cat["transition_state"] - cat["reactant"]) * HARTREE_TO_KCAL,
                "from_apart": (cat["transition_state"] - apart) * HARTREE_TO_KCAL,
                "binding": (cat["reactant"] - apart) * HARTREE_TO_KCAL,
            }
        return {"name": self.catalyst_name, "barriers": out}

    def _answer(self, block: dict) -> str:
        lv = self.level.label
        first = block["paths"][self.paths[0].name]
        b = first["barriers"][lv]
        text = f"The barrier is {b['forward']:.1f} kcal/mol at {lv}, and the reaction energy {b['reaction']:+.1f}."
        if CATALYST in block:
            c = block[CATALYST]["barriers"][lv]
            # the higher of the two is what the catalysed reaction has to climb
            climb = max(c["from_complex"], c["from_apart"])
            verb = "lowers" if climb < c["uncatalysed"] else "does not lower"
            text = (
                f"{_capital(self.catalyst_name)} {verb} the barrier: {c['uncatalysed']:.1f} kcal/mol without it, "
                f"{c['from_complex']:.1f} with it, counted from the reactant and {self.catalyst_name} together, or "
                f"{c['from_apart']:.1f} counted from the two apart ({lv}). The reaction energy is "
                f"{b['reaction']:+.1f}."
            )
        text += (
            " Each transition state was followed downhill both ways, to the given reactant and product."
            if len(self.paths) > 1
            else " The transition state was followed downhill both ways, to the given reactant and product."
        )
        for p in self.paths:
            for side, up in block["paths"][p.name]["feet_above_given"].items():
                if abs(up) > SAME:
                    where = "above" if up > 0 else "below"
                    text += (
                        f" The {p.name} path ends in another shape of the {side}, {abs(up):.1f} kcal/mol {where} "
                        "the one given."
                    )
        return text

    def _metrics(self, block: dict):
        for name, b in block["paths"].items():
            for lv, v in b["barriers"].items():
                for what, x in v.items():
                    yield metric(f"reaction.{what}", x, "kcal/mol", path=name, level=lv)
        for lv, v in block.get(CATALYST, {}).get("barriers", {}).items():
            yield metric("reaction.forward_from_apart", v["from_apart"], "kcal/mol", path="catalysed", level=lv)


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]


def _names(geom: Geometry) -> str:
    """The molecules in a geometry, named by which atom is bonded to which."""
    return " + ".join(f"{n} {m}" if n > 1 else m for m, n in sorted(molecules(geom).items()))


def _changing(points: dict[str, Geometry], ends: list[frozenset]) -> list[dict]:
    """The bonds that break or form, and how long each is at every point (Angstrom)."""
    out = []
    for i, j in sorted(ends[0] ^ ends[1]):
        g = points["reactant"]
        row: dict = {"atoms": f"{g.symbols[i]}{i + 1}-{g.symbols[j]}{j + 1}"}
        row["what"] = "breaks" if (i, j) in ends[0] else "forms"
        for k, p in points.items():
            row[k] = float(((p.array[i] - p.array[j]) ** 2).sum() ** 0.5)
        out.append(row)
    return out


def build(cfg: dict) -> ReactionPlan:
    sec, cat = cfg[SECTION], cfg.get(CATALYST)
    search, level = Level.parse(sec.get("search", SEARCH)), Level.parse(sec["level"])
    energies = parse_levels(SECTION, "energies", sec["energies"]) if "energies" in sec else []
    for lv in (search, level, *energies):
        lv.check()
    charge = sec.get("charge", 0)
    files, paths = {}, []
    a, files["reactant"] = _read(cfg, SECTION, "reactant", charge)
    b, files["product"] = _read(cfg, SECTION, "product", charge)
    _check_ends(SECTION, a, b)
    paths.append(Path_("uncatalysed", a, b))
    plan = ReactionPlan(
        search,
        level,
        energies,
        sec.get("max_steps", MAX_STEPS),
        sec.get("downhill", DOWNHILL),
        paths,
        files,
    )
    if cat is not None:
        q = cat.get("charge", 0)
        plan.catalyst, files[CATALYST] = _read(cfg, CATALYST, "molecule", q)
        ca, files["catalysed_reactant"] = _read(cfg, CATALYST, "reactant", charge + q)
        cb, files["catalysed_product"] = _read(cfg, CATALYST, "product", charge + q)
        _check_ends(CATALYST, ca, cb)
        alone = molecules(plan.catalyst)
        for key, whole, part in (("reactant", ca, a), ("product", cb, b)):
            want: Counter[str] = molecules(part) + alone
            if molecules(whole) != want:
                raise ConfigError(
                    f"[{CATALYST}] {key} holds {_names(whole)}; it must hold the {key} of [{SECTION}] and the "
                    f"catalyst, {' + '.join(sorted(want.elements()))}, or the two barriers are of different reactions"
                )
        paths.append(Path_("catalysed", ca, cb))
        plan.catalyst_name = cat.get("name") or plan.catalyst_name
    return plan


def format_results(results: dict) -> str:
    r = results[SECTION]
    lines = []
    for name, b in r["paths"].items():
        lines.append(f"{name}")
        for lv, v in b["barriers"].items():
            lines.append(
                f"  {lv:24s} barrier {v['forward']:7.2f} forward, {v['reverse']:7.2f} back; reaction energy "
                f"{v['reaction']:+7.2f} kcal/mol"
            )
        lines.append("  bond (Angstrom)     reactant   transition state   product")
        for d in b["distances"]:
            lines.append(
                f"  {d['atoms']:8s} {d['what']:8s} {d['reactant']:10.3f} {d['transition_state']:18.3f} "
                f"{d['product']:9.3f}"
            )
        lines.append("")
    if CATALYST in r:
        c = r[CATALYST]
        lines.append(f"barrier in kcal/mol         without   with {c['name']}, from the complex   from the two apart")
        for lv, v in c["barriers"].items():
            lines.append(f"  {lv:24s} {v['uncatalysed']:8.2f} {v['from_complex']:24.2f} {v['from_apart']:20.2f}")
        lines.append("")
    lines.append("electronic energies: no zero-point energy, temperature or entropy")
    lines.append(f"geometries: {', '.join(results['files'])}")
    return "\n".join(lines)
