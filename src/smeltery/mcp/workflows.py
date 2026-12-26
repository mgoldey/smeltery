"""The MCP tools' side of `smeltery.workflows`, with no MCP in sight (as `screening` is for the screens).

* `submit(cfg, ...)`  check a workflow config, price what can be priced, and queue it: a handle at once;
* `result(handle)`    a finished workflow's answer, its numbers and its files, read from the run's own record.

Following one is `screening.status`: a handle is a run directory whichever tool made it.
"""

from __future__ import annotations

import contextlib
import json
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from . import screening
from .screening import Ceiling, Cost, Refusal

#: Reference sets that ship with smeltery: the name a caller gives, and the file inside `smeltery.workflows.examples`.
REFERENCE_SETS = {"alkane-conformers": "alkane-benchmark/aconf.toml"}
NO_COST_MODEL = "smeltery has no cost model for these calculations: their number and size are what is known"


@dataclass
class Submitted:
    """What a workflow tool returns, submitted or not."""

    submitted: bool
    handle: str | None
    job_id: str | None
    state: str | None
    workflow: str
    campaign: str
    #: What would run, in one sentence.
    does: str
    levels: list[str]
    #: How many calculations; None when it depends on what the earlier ones find.
    calculations: int | None
    ceiling: Ceiling
    note: str


@dataclass
class Number:
    """One final number, with what it is about in `labels`."""

    name: str
    value: float
    unit: str | None
    labels: dict[str, str] = field(default_factory=dict)


@dataclass
class Result:
    """A finished workflow, from its record."""

    handle: str
    workflow: str
    campaign: str
    #: The answer in a sentence or two.
    answer: str
    numbers: list[Number]
    #: The workflow's own block of the record, as recorded: per entry, per stage or per path.
    details: dict
    #: Files the run wrote beside its record (absolute paths): geometries, a path.
    files: list[str]
    calculations: int
    reused: int
    failed: int
    record: str


def reference_set(name: str) -> str:
    """The file a caller's `reference_set` means: a shipped set by name, or a path."""
    from importlib import resources

    if name in REFERENCE_SETS:
        node = resources.files("smeltery.workflows").joinpath("examples")
        for part in REFERENCE_SETS[name].split("/"):
            node = node.joinpath(part)
        return str(node)
    p = Path(name).expanduser()
    if not p.is_file():
        raise Refusal(
            f"reference_set {name!r} is neither a file nor a set smeltery ships ({', '.join(sorted(REFERENCE_SETS))}). "
            "docs/workflows.md has the file's format"
        )
    return str(p.resolve())


@contextlib.contextmanager
def _files(cfg: dict, given: dict[tuple[str, str], str]) -> Iterator[dict]:
    """`cfg` with each `(table, key)` of `given` naming a file: the path as given, or, for a value that is a geometry
    itself (an XYZ text), a file holding it that lives until the run has staged its own copy."""
    with tempfile.TemporaryDirectory(prefix="smeltery-given-") as tmp:
        for (table, key), value in given.items():
            if "\n" in value.strip():
                path = Path(tmp) / f"{table}-{key}.xyz"
                path.write_text(value.strip("\n") + "\n", encoding="utf-8")
            else:
                path = Path(value).expanduser().resolve()
                if not path.is_file():
                    raise Refusal(f"{key} {value!r} is not a file, nor the text of an XYZ geometry")
            cfg.setdefault(table, {})[key] = str(path)
        yield cfg


def submit(
    cfg: dict,
    *,
    settings,
    given: dict[tuple[str, str], str] | None = None,
    out_dir: str | None = None,
    root: str | None = None,
    dry_run: bool = False,
    confirm: bool = False,
    backend=None,
) -> Submitted:
    """Check, then (unless `dry_run`) queue. Every refusal `smeltery run` would make is made here, before a job."""
    from .. import jobs, workflows
    from ..config import ConfigError, validate_config

    with _files(json.loads(json.dumps(cfg)), given or {}) as cfg:
        try:
            validate_config(cfg)
            kind = workflows.kind_of(cfg) or ""
            plan = workflows.module(kind).build(cfg)
        except ConfigError as e:
            raise Refusal(str(e)) from e
        cost = Cost(plan.molecules, 1, plan.planned or 0, None, NO_COST_MODEL, None, "unknown", NO_COST_MODEL)
        ceiling = screening.check_ceiling(cost, settings)
        known = (kind, cfg["campaign"], plan.describe(), [t["level"] for t in plan.tiers], plan.planned, ceiling)
        how = "To run it anyway, call this tool again with confirm=True."
        over = "; ".join(ceiling.over)
        if dry_run:
            note = "Nothing was submitted: this is the plan only."
            return Submitted(
                False, None, None, None, *known, note + (f" It is over the ceiling ({over}). {how}" if over else "")
            )
        if ceiling.exceeded and not confirm:
            raise Refusal(f"refusing to submit: {over}. {how}")
        backend = backend if backend is not None else screening._backend(settings, root=root)
        if getattr(backend, "name", None) == "temporal":
            raise Refusal(f"a {kind} workflow runs on the local job backend; SMELTERY_BACKEND is temporal")
        run_dir = screening._run_dir(out_dir, cfg["campaign"], settings, root)
        try:
            handle = backend.submit(jobs.campaign_spec(jobs.write_config(run_dir, cfg), run_dir))
        except jobs.JobError as e:
            raise Refusal(str(e)) from e
        except OSError as e:
            raise Refusal(f"cannot write the run into {run_dir}: {e}") from e
    state = backend.status(handle).state.value
    note = "Submitted. Poll run_status(handle); once it is complete, run_result(handle) has the answer."
    if over:
        note += f" The configured ceiling was overridden with confirm=True ({over})."
    return Submitted(True, str(run_dir), handle.job_id, state, *known, note)


def result(handle: str, *, settings, root: str | None = None, backend=None) -> Result:
    """The answer of a finished workflow, or a refusal naming the tool that does answer."""
    h, _ = screening._handle(handle, settings, root, backend)
    run_dir = Path(h.run_dir)
    path = screening._record_path(run_dir)
    if path is None:
        st = screening.status(handle, settings=settings, root=root, backend=backend)
        why = f" ({st.message})" if st.message else ""
        raise Refusal(f"this run has no result: it is {st.state}{why}. run_status(handle) says how far it got")
    record = json.loads(path.read_text(encoding="utf-8"))
    results = record.get("results") or {}
    kind = results.get("workflow")
    if kind is None:
        raise Refusal("this run is a screen: ask explain_drop about a molecule in it, or run_status for its stages")
    calcs = results["calculations"]
    return Result(
        handle=str(run_dir),
        workflow=kind,
        campaign=record["campaign"],
        answer=results["answer"],
        numbers=[Number(m["name"], m["value"], m["unit"], m["labels"]) for m in results["metrics"]],
        details=results[kind],
        files=[str(run_dir / f) for f in results["files"]],
        calculations=calcs["total"],
        reused=calcs["reused"],
        failed=calcs["failed"],
        record=str(path),
    )
