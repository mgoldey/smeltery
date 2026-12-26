"""Workflows: the calculations people script by hand, as configs `smeltery run` takes.

A screen (docs/configs.md) ranks analogues of a parent in a pocket. These ask a different question, so they have no
parent, pocket or cut, and each has its own top-level section:

    [benchmark]   run one or more methods over a reference set and report their errors (`benchmark_set`)
    [refine]      optimize geometries with one method after another, each dearer than the last (`refine`)
    [reaction]    find the transition state between a reactant and a product, and what a catalyst does (`reaction`)

What they share with a screen: the config is staged into OUT, every calculation goes through the stage store and is
keyed by its engine, build, task and settings (`smeltery.reuse`), the run record and the core record are written the
same way, and a campaign job (`smeltery submit`, `smeltery mcp`) runs them unchanged.

A workflow module provides `SECTION`, `INPUTS` (the config values that name files), `validate(cfg)` and `build(cfg)`.
`build` returns a plan with `inputs`, `tiers`, `planned` (how many calculations, None when it depends on the
answers), `describe()` and `run(calc) -> results`; `format_results(results)` is what the command prints.
"""

from __future__ import annotations

import importlib
import json
import time
from pathlib import Path
from types import ModuleType

from ..config import ConfigError, StageError

#: Config section -> the module that runs it.
KINDS: dict[str, str] = {"benchmark": "benchmark_set", "refine": "refine", "reaction": "reaction"}
#: What a live run says about itself, for `run_status`: `{"workflow", "planned"}`. Removed when the record is written.
PROGRESS = "workflow.json"
CALCS = "calcs.jsonl"


def kind_of(cfg: dict) -> str | None:
    """The workflow a config asks for, or None for a screen."""
    return next((k for k in KINDS if k in cfg), None)


def module(kind: str) -> ModuleType:
    return importlib.import_module(f".{KINDS[kind]}", __package__)


def input_paths() -> tuple[tuple[str, str], ...]:
    """(table, key) of every workflow config value that may name an input file, for staging."""
    return tuple(pair for k in KINDS for pair in module(k).INPUTS)


def validate(cfg: dict) -> dict:
    """Check a workflow config; return it unchanged or raise ConfigError naming the first problem."""
    from ..config import _validate_run

    kind = kind_of(cfg)
    assert kind is not None
    found = [k for k in KINDS if k in cfg]
    if len(found) > 1:
        raise ConfigError(f"{' and '.join(f'[{k}]' for k in found)} are different workflows; keep one")
    if not isinstance(cfg.get("campaign"), str) or not cfg["campaign"]:
        raise ConfigError("missing required key 'campaign'")
    mod = module(kind)
    allowed = {"campaign", "run", *mod.TABLES}
    extra = sorted(k for k in cfg if k not in allowed and k != "_dir")
    if extra:
        raise ConfigError(f"a [{kind}] workflow takes {sorted(allowed)}; it cannot be combined with {extra}")
    for table in mod.TABLES:
        if table in cfg and not isinstance(cfg[table], dict):
            raise ConfigError(f"[{table}] must be a table")
    _validate_run(cfg)
    mod.validate(cfg)
    return cfg


def check_keys(table: str, got: dict, allowed: tuple[str, ...]) -> None:
    extra = sorted(set(got) - set(allowed))
    if extra:
        raise ConfigError(f"unknown key(s) {extra} in [{table}]; allowed: {sorted(allowed)}")


def positive_int(table: str, key: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ConfigError(f"[{table}] {key} must be a whole number of at least 1, got {value!r}")
    return value


def positive(table: str, key: str, value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0 < value < float("inf"):
        raise ConfigError(f"[{table}] {key} must be a number above 0, got {value!r}")
    return float(value)


def input_file(cfg: dict, table: str, key: str) -> Path:
    """The file `[table] key` names, resolved against the config's own directory."""
    p = Path(cfg[table][key])
    p = p if p.is_absolute() else Path(cfg.get("_dir", ".")) / p
    if not p.is_file():
        raise ConfigError(f"[{table}] {key}: {p} is not a file")
    return p


def stage_row(stage: str, kind: str, n_in: int, n_out: int, seconds: float | None = None) -> dict:
    """One `results.funnel` row: what went into a stage and what came out."""
    return {"stage": stage, "kind": kind, "candidates_in": n_in, "candidates_out": n_out, "seconds": seconds}


def metric(name: str, value: float, unit: str | None, direction: str | None = None, **labels: str) -> dict:
    """One final number of a workflow (`results.metrics`), which the core record carries as it stands."""
    return {"name": name, "value": float(value), "unit": unit, "direction": direction, "labels": labels}


def run(cfg: dict, out_dir: Path, *, stages=None, config_info: dict | None = None, lineage: dict | None = None):
    """Run a validated workflow config; write its record, its files and OUT/calcs.jsonl. Returns (path, record)."""
    from .. import engines
    from ..record import RunRecord, input_digest, write_text_atomic
    from .levels import CalculationError, Calculator

    kind = kind_of(cfg)
    assert kind is not None
    plan = module(kind).build(cfg)
    if stages is not None:
        stages.run_id = input_digest(plan.inputs, plan.tiers)[:12]
    calc = Calculator(stages)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    write_text_atomic(out_dir / PROGRESS, json.dumps({"workflow": kind, "planned": plan.planned}))
    t0 = time.perf_counter()
    try:
        results = plan.run(calc)
    except CalculationError as e:
        raise StageError(f"[{kind}] {e}", stage=kind) from e
    finally:  # a failed run still leaves every calculation it did
        rows = "".join(json.dumps(r, sort_keys=True) + "\n" for r in calc.log)
        write_text_atomic(out_dir / CALCS, rows)
    files = results.pop("files", {})
    for name, text in files.items():
        write_text_atomic(out_dir / name, text)
    results = {
        "workflow": kind,
        **results,
        "files": sorted(files),
        "calculations": {
            "total": len(calc.log),
            "reused": sum(1 for r in calc.log if r.get("reused")),
            "failed": sum(1 for r in calc.log if not r["ok"]),
            "file": CALCS,
        },
        "seconds": time.perf_counter() - t0,
    }
    if config_info is not None:
        results["config"] = config_info
    if lineage is not None:
        results["lineage"] = lineage
    summary = stages.summary() if stages is not None else None
    if summary is not None:
        results["reuse"] = summary
    rec = RunRecord(
        cfg["campaign"],
        plan.inputs,
        plan.tiers,
        results,
        blocks=list(calc.asked.values()),
        engines=engines.identities(calc.engine_names),
    )
    path = out_dir / f"run-{rec.input_digest[:12]}.json"
    write_text_atomic(path, rec.to_json())
    (out_dir / PROGRESS).unlink(missing_ok=True)
    return path, rec


def describe(cfg: dict) -> str:
    """`smeltery run --plan`: what would run, with no calculation."""
    from ..record import input_digest

    plan = module(kind_of(cfg) or "").build(cfg)
    count = "depends on the answers" if plan.planned is None else str(plan.planned)
    return "\n".join(
        [
            f"campaign {cfg['campaign']}: {plan.describe()}",
            f"calculations: {count}",
            "plan OK (nothing computed)",
            f"input_digest {input_digest(plan.inputs, plan.tiers)}",
        ]
    )


def format_results(results: dict) -> str:
    """The run's answer as text: one sentence, then the workflow's own table."""
    return f"{results['answer']}\n\n{module(results['workflow']).format_results(results)}"
