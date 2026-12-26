"""`[benchmark]`: run one or more methods over a reference set and report how far off each one is.

    campaign = "alkane-conformers"

    [benchmark]
    set = "aconf.toml"
    levels = ["pbe/def2-tzvp", "pbe-d3bj/def2-tzvp"]

A reference set is one TOML file holding its geometries, so a run stages one file and one hash names everything it
was measured against:

    schema = "smeltery.reference-set/1"
    name = "my-set"
    title = "What the numbers are"
    unit = "kcal/mol"
    source = "Where the reference values were published"

    [[structure]]
    name = "reactant"
    charge = 0
    xyz = '''...an XYZ file, in Angstrom...'''

    [[entry]]
    name = "isomerisation"
    reference = 12.3
    stoichiometry = { reactant = -1, product = 1 }

Each structure is computed once per level at the geometry given: nothing is optimized, because the reference values
belong to those geometries. An entry's value is the stoichiometric sum of its structures' energies.

**A failed calculation** costs the entries that need it and is reported by name. The statistics then cover the
entries that did finish and say how many; they are never quietly taken over a smaller set.

**Which method is better** is answered only when the set can tell. Two levels are compared on the same entries, by
the mean of |error of a| - |error of b| with its standard error, and the difference is called only past two of those.
Entries that share a structure (every conformer measured from one reference conformer) are not independent, so that
standard error is a lower bound, and the record says how many entries share one.
"""

from __future__ import annotations

import itertools
import math
import statistics
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path

from ..config import ConfigError, StageError
from ..model import HARTREE_TO_KCAL
from ..record import file_sha256
from . import check_keys, input_file, metric, stage_row
from .levels import CalculationError, Calculator, Geometry, Level, closed_shell_problem, parse_xyz

SECTION = "benchmark"
TABLES = (SECTION,)
INPUTS = ((SECTION, "set"),)
KEYS = ("set", "levels")
SCHEMA = "smeltery.reference-set/1"
#: Hartree to the units a set may state its references in.
UNITS = {"kcal/mol": HARTREE_TO_KCAL, "kJ/mol": HARTREE_TO_KCAL * 4.184, "eV": 27.211386245988, "hartree": 1.0}
#: How many standard errors a mean difference in |error| has to clear before one level is called better.
Z = 2.0


@dataclass(frozen=True)
class Entry:
    name: str
    reference: float
    stoichiometry: tuple[tuple[str, float], ...]


@dataclass(frozen=True)
class ReferenceSet:
    name: str
    title: str
    unit: str
    source: str
    structures: dict[str, Geometry]
    entries: tuple[Entry, ...]
    sha256: str

    @property
    def shared(self) -> int:
        """Entries that have a structure in common with another entry."""
        uses: dict[str, int] = {}
        for e in self.entries:
            for s, _ in e.stoichiometry:
                uses[s] = uses.get(s, 0) + 1
        return sum(1 for e in self.entries if any(uses[s] > 1 for s, _ in e.stoichiometry))


def load_set(path: Path) -> ReferenceSet:
    """Read a reference set, refusing an incomplete one: a benchmark is only as good as what it is measured against."""
    try:
        doc = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        raise ConfigError(f"cannot read the reference set {path}: {e}") from None
    where = f"reference set {Path(path).name}"
    if doc.get("schema") != SCHEMA:
        raise ConfigError(f"{where}: schema must be {SCHEMA!r}, got {doc.get('schema')!r}")
    for key in ("name", "title", "unit", "source"):
        if not isinstance(doc.get(key), str) or not doc[key].strip():
            raise ConfigError(f"{where}: {key!r} is missing; say what the reference values are and where they are from")
    if doc["unit"] not in UNITS:
        raise ConfigError(f"{where}: unit {doc['unit']!r} is not one of {sorted(UNITS)}")
    structures: dict[str, Geometry] = {}
    for s in doc.get("structure") or []:
        name = s.get("name")
        if not isinstance(name, str) or not name or name in structures:
            raise ConfigError(f"{where}: every structure needs a name of its own, got {name!r}")
        charge = s.get("charge", 0)
        if isinstance(charge, bool) or not isinstance(charge, int):
            raise ConfigError(f"{where}: structure {name!r} has charge {charge!r}, not a whole number")
        frames = parse_xyz(str(s.get("xyz") or ""), charge, f"{where}, structure {name!r}")
        if len(frames) != 1:
            raise ConfigError(f"{where}: structure {name!r} holds {len(frames)} geometries; give it one")
        if why := closed_shell_problem(frames[0]):
            raise ConfigError(f"{where}: structure {name!r}: {why}")
        structures[name] = frames[0]
    entries = tuple(_entry(e, structures, where) for e in doc.get("entry") or [])
    if not entries:
        raise ConfigError(f"{where}: holds no [[entry]]")
    names = [e.name for e in entries]
    if len(set(names)) != len(names):
        raise ConfigError(f"{where}: two entries share a name")
    used = {s for e in entries for s, _ in e.stoichiometry}
    if unused := sorted(set(structures) - used):
        raise ConfigError(f"{where}: no entry uses structure(s) {unused}")
    return ReferenceSet(
        doc["name"], doc["title"], doc["unit"], doc["source"], structures, entries, file_sha256(Path(path))
    )


def _entry(e: dict, structures: dict[str, Geometry], where: str) -> Entry:
    name, ref, stoich = e.get("name"), e.get("reference"), e.get("stoichiometry")
    if not isinstance(name, str) or not name:
        raise ConfigError(f"{where}: an entry has no name")
    if isinstance(ref, bool) or not isinstance(ref, int | float) or not math.isfinite(ref):
        raise ConfigError(f"{where}: entry {name!r} has no reference value")
    if not isinstance(stoich, dict) or not stoich:
        raise ConfigError(f"{where}: entry {name!r} has no stoichiometry")
    totals: dict[str, float] = {}
    for s, n in stoich.items():
        if s not in structures:
            raise ConfigError(f"{where}: entry {name!r} names structure {s!r}, which the set does not hold")
        if isinstance(n, bool) or not isinstance(n, int | float) or n == 0:
            raise ConfigError(f"{where}: entry {name!r}: {s} has coefficient {n!r}")
        for a in structures[s].symbols:
            totals[a] = totals.get(a, 0.0) + n
        totals["charge"] = totals.get("charge", 0.0) + n * structures[s].charge
    if off := sorted(k for k, v in totals.items() if abs(v) > 1e-9):
        raise ConfigError(f"{where}: entry {name!r} does not balance in {', '.join(off)}")
    return Entry(name, float(ref), tuple((s, float(n)) for s, n in stoich.items()))


def parse_levels(table: str, key: str, value: object) -> list[Level]:
    """A config's list of levels, each different, each one this install can run."""
    if not isinstance(value, list) or not value:
        raise ConfigError(f"[{table}] {key} must be a list of levels of theory, e.g. ['pbe-d3bj/def2-svp']")
    levels = [Level.parse(v) for v in value]
    if len(set(levels)) != len(levels):
        raise ConfigError(f"[{table}] {key} names one level twice")
    return levels


def validate(cfg: dict) -> None:
    sec = cfg[SECTION]
    check_keys(SECTION, sec, KEYS)
    for key in KEYS:
        if key not in sec:
            raise ConfigError(f"[{SECTION}] is missing {key!r}")
    if not isinstance(sec["set"], str):
        raise ConfigError(f"[{SECTION}] set must name a reference set file")
    for level in parse_levels(SECTION, "levels", sec["levels"]):
        if level.method == "mmff94":
            raise ConfigError(f"[{SECTION}] MMFF94 needs bonds, and a reference set holds only coordinates")


@dataclass
class BenchmarkPlan:
    reference: ReferenceSet
    levels: list[Level]

    @property
    def molecules(self) -> int:
        return len(self.reference.structures)

    @property
    def planned(self) -> int:
        return len(self.reference.structures) * len({lv.undispersed for lv in self.levels})

    @property
    def inputs(self) -> dict:
        r = self.reference
        return {
            SECTION: {"set": r.name, "sha256": r.sha256, "entries": len(r.entries), "structures": len(r.structures)}
        }

    @property
    def tiers(self) -> list[dict]:
        return [{"name": "energy", "task": "single_point", **lv.settings()} for lv in self.levels]

    def describe(self) -> str:
        r = self.reference
        return (
            f"{', '.join(lv.label for lv in self.levels)} over {r.name}: {len(r.entries)} entries from "
            f"{len(r.structures)} structures ({r.title})"
        )

    def run(self, calc: Calculator) -> dict:
        r = self.reference
        energies: dict[str, dict[str, float]] = {}
        failures, funnel = [], []
        for level in self.levels:
            t0, got = time.perf_counter(), {}
            for name, geom in r.structures.items():
                try:
                    got[name] = calc.energy(level, geom, name)
                except CalculationError as e:
                    failures.append({"level": level.label, "structure": name, "error": str(e)})
            energies[level.label] = got
            funnel.append(
                stage_row(f"energy-{level.slug}", "measure", len(r.structures), len(got), time.perf_counter() - t0)
            )
        rows = [self._row(e, energies) for e in r.entries]
        stats = [statistics_of(lv.label, rows) for lv in self.levels]
        if not any(s["n"] for s in stats):
            raise StageError(f"[{SECTION}] no entry finished: {failures[0]['error']}", stage=SECTION)
        pairs = [compare(a.label, b.label, rows) for a, b in itertools.combinations(self.levels, 2)]
        labels = {s["level"]: s for s in stats}
        return {
            "answer": answer(r, stats, pairs),
            "funnel": funnel,
            "metrics": [
                metric(f"benchmark.{k}", labels[lv][k], r.unit, "min" if k in ("mae", "rmsd") else None, level=lv)
                for lv in labels
                for k in ("mae", "mean_error", "rmsd", "max_abs_error")
                if labels[lv][k] is not None
            ],
            SECTION: {
                "set": {
                    "name": r.name,
                    "title": r.title,
                    "source": r.source,
                    "unit": r.unit,
                    "entries": len(r.entries),
                    "entries_sharing_a_structure": r.shared,
                },
                "levels": stats,
                "entries": rows,
                "comparisons": pairs,
                "failures": failures,
            },
        }

    def _row(self, e: Entry, energies: dict[str, dict[str, float]]) -> dict:
        factor = UNITS[self.reference.unit]
        values: dict[str, float | None] = {}
        for label, got in energies.items():
            whole = all(s in got for s, _ in e.stoichiometry)
            values[label] = factor * sum(n * got[s] for s, n in e.stoichiometry) if whole else None
        errors = {k: None if v is None else v - e.reference for k, v in values.items()}
        return {"name": e.name, "reference": e.reference, "values": values, "errors": errors}


def statistics_of(label: str, rows: list[dict]) -> dict:
    """One level's errors (computed minus reference) over the entries it finished."""
    got = [(r["name"], r["errors"][label]) for r in rows if r["errors"][label] is not None]
    out: dict = {"level": label, "n": len(got), "of": len(rows)}
    if not got:
        return {**out, "mae": None, "mean_error": None, "rmsd": None, "max_abs_error": None, "worst": None}
    errs = [e for _, e in got]
    worst = max(got, key=lambda t: abs(t[1]))
    return {
        **out,
        "mae": statistics.fmean(abs(e) for e in errs),
        "mean_error": statistics.fmean(errs),
        "rmsd": math.sqrt(statistics.fmean(e * e for e in errs)),
        "max_abs_error": abs(worst[1]),
        "worst": worst[0],
    }


def compare(a: str, b: str, rows: list[dict]) -> dict:
    """Whether the set can tell level `a` from level `b` (module docstring)."""
    d = [
        abs(r["errors"][a]) - abs(r["errors"][b])
        for r in rows
        if r["errors"][a] is not None and r["errors"][b] is not None
    ]
    out = {"a": a, "b": b, "n": len(d), "difference": None, "sem": None, "better": None}
    if len(d) < 3:  # a spread from two numbers says nothing about a third
        return out
    mean, sem = statistics.fmean(d), statistics.stdev(d) / math.sqrt(len(d))
    better = None if abs(mean) <= Z * sem else (b if mean > 0 else a)
    return {**out, "difference": mean, "sem": sem, "better": better}


def answer(r: ReferenceSet, stats: list[dict], pairs: list[dict]) -> str:
    done = [s for s in stats if s["n"]]
    each = "; ".join(
        f"{s['level']} is off by {s['mae']:.2f} {r.unit} on average"
        + ("" if s["n"] == s["of"] else f" (over {s['n']} of {s['of']} entries: the rest failed)")
        for s in done
    )
    text = f"On {r.name} ({len(r.entries)} entries), {each}."
    if len(pairs) == 1 and pairs[0]["difference"] is not None:
        p = pairs[0]
        text += (
            f" {p['better']} is the better of the two on this set."
            if p["better"]
            else " The set cannot tell the two apart."
        )
    return text


def build(cfg: dict) -> BenchmarkPlan:
    reference = load_set(input_file(cfg, SECTION, "set"))
    levels = parse_levels(SECTION, "levels", cfg[SECTION]["levels"])
    for level in levels:
        level.check()
    return BenchmarkPlan(reference, levels)


#: The rows under the table: the statistic in the record, and what to call it. Named here rather than inline
#: because the column width has to be wide enough for these labels too.
_SUMMARY_ROWS: tuple[tuple[str, str], ...] = (
    ("mae", "mean |error|"),
    ("mean_error", "mean error"),
    ("rmsd", "RMSD"),
    ("max_abs_error", "max"),
)


def format_results(results: dict) -> str:
    b = results[SECTION]
    unit = b["set"]["unit"]
    labels = [s["level"] for s in b["levels"]]
    # Wide enough for the summary labels below as well as the entry names, or a label longer than the longest
    # name pushes its own row's numbers out of the column: "mean |error|" is twelve characters and an entry name
    # is often six, which left the averages a few spaces right of the figures they average.
    width = max(len("entry"), *(len(r["name"]) for r in b["entries"]), *(len(n) for _, n in _SUMMARY_ROWS))
    cols = [max(len(x), 10) for x in labels]
    head = f"{'entry':{width}s} {'reference':>10s}  " + "  ".join(f"{x:>{c}s}" for x, c in zip(labels, cols))
    lines = [f"{b['set']['title']} ({unit}); errors are computed minus reference", "", head]

    def cell(v: float | None, c: int) -> str:
        return f"{'failed':>{c}s}" if v is None else f"{v:>+{c}.2f}"

    for r in b["entries"]:
        errs = "  ".join(cell(r["errors"][x], c) for x, c in zip(labels, cols))
        lines.append(f"{r['name']:{width}s} {r['reference']:10.2f}  {errs}")
    lines.append("")
    for key, name in _SUMMARY_ROWS:
        vals = "  ".join(cell(s[key], c) for s, c in zip(b["levels"], cols))
        lines.append(f"{name:{width}s} {'':10s}  {vals}")
    for p in b["comparisons"]:
        if p["difference"] is None:
            continue
        verdict = f"{p['better']} is better" if p["better"] else "not resolved"
        lines.append(
            f"\n{p['a']} vs {p['b']}: |error| differs by {p['difference']:+.2f} +/- {p['sem']:.2f} {unit} on average: "
            f"{verdict}"
        )
    if b["comparisons"] and b["set"]["entries_sharing_a_structure"]:
        lines.append(
            f"({b['set']['entries_sharing_a_structure']} of {b['set']['entries']} entries share a structure, so they "
            "are not independent and those +/- are lower bounds)"
        )
    for f in b["failures"]:
        lines.append(f"failed: {f['structure']} at {f['level']}: {f['error']}")
    lines.append(f"\nreference values: {b['set']['source']}")
    return "\n".join(lines)
