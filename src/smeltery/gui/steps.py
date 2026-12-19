"""A pipeline drawn as six steps, each edited in place.

Pure data for the UI: which methods a step offers and which is placed, what its knobs are now and were in a
baseline, and whether the step is ready, off, changed or stale. The rules stay in `Pipeline.check()`; this only
sorts its issues into steps and compares two pipelines.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from smeltery.methods.catalog import method

from .pipeline import Issue, Pipeline

#: (key, label) of the six steps, in data-flow order. Ligands holds the campaign, parent, candidates and decisions,
#: which are inputs of the pipeline and not methods; which methods each other step offers is its registrations'
#: `step` (`step_table`).
STEP_LABELS: tuple[tuple[str, str], ...] = (
    ("active_site", "Active site"),
    ("ligands", "Ligands"),  # campaign, parent, candidates, decisions
    ("poses", "Paired poses"),
    ("checks", "Pose checks"),
    ("measure", "ΔE_int"),
    ("cut", "Cut"),
)


def step_table() -> tuple[tuple[str, str, tuple[str, ...]], ...]:
    """(key, label, catalog methods the step offers), from each wired registration's `step`, in catalog order."""
    from ..methods import registry

    specs = [s for s in registry().values() if s.wired]
    return tuple((key, label, tuple(s.key for s in specs if s.step == key)) for key, label in STEP_LABELS)


def __getattr__(name: str):
    if name == "STEPS":  # derived on every read, so a registration made later is in its step
        return step_table()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


State = Literal["ready", "needs_input", "off", "changed", "stale", "unused"]

#: What flows into and out of each step (static: the order of the steps is the data flow).
_INPUTS: dict[str, list[dict]] = {
    "active_site": [{"from": None, "text": "a PDB code or a prepared pocket"}],
    "ligands": [{"from": None, "text": "the campaign, the parent and the candidates"}],
    "poses": [
        {"from": "active_site", "text": "the receptor and its box"},
        {"from": "ligands", "text": "the parent and its analogues"},
    ],
    "checks": [{"from": "poses", "text": "the paired poses"}],
    "measure": [
        {"from": "poses", "text": "the paired poses"},
        {"from": "active_site", "text": "the pocket field"},
    ],
    "cut": [{"from": "measure", "text": "each analogue's ΔE_int against the parent"}],
}
_GIVES: dict[str, list[dict]] = {
    "active_site": [
        {"to": "poses", "text": "the receptor and its box"},
        {"to": "measure", "text": "the pocket field"},
    ],
    "ligands": [{"to": "poses", "text": "the molecules to pose"}],
    "poses": [{"to": "checks", "text": "one pose per analogue"}, {"to": "measure", "text": "the poses to score"}],
    "checks": [{"to": "measure", "text": "the poses that pass"}],
    "measure": [{"to": "cut", "text": "ΔE_int per analogue"}],
    "cut": [],
}


#: An absorption pipeline (`[excited_states]`, smeltery.excited_run) ranks molecules by their band: it has no pocket,
#: no poses and no pose checks, so those steps are "unused" (not "off": there is nothing to add), and the measure and
#: cut steps say what flows through them instead of a field interaction energy.
_EXCITED_UNUSED = ("active_site", "poses", "checks")
_EXCITED_LABEL = {"measure": "Absorption band"}
_EXCITED_MEASURE = ("excited_states", "calibration")
_EXCITED_INPUTS: dict[str, list[dict]] = {
    "measure": [{"from": "ligands", "text": "the parent and its analogues (and any reference dyes it calibrates on)"}],
    "cut": [{"from": "measure", "text": "each analogue's distance from the target band, against the parent's"}],
}
_EXCITED_GIVES: dict[str, list[dict]] = {
    "ligands": [{"to": "measure", "text": "the molecules to compute"}],
    "measure": [{"to": "cut", "text": "|lambda_max - target| per molecule, calibrated when [calibration] is placed"}],
}
_UNUSED_SUMMARY = "Not used: this pipeline ranks molecules by their absorption band, with no pocket and no poses."


@dataclass
class StepView:
    key: str
    label: str
    summary: str  # from the catalog `Method.summary` of the placed method (or the first one offered)
    state: State
    inputs: list[dict]  # {"from": step key | None, "text": str}
    gives: list[dict]  # {"to": step key, "text": str}
    methods: list[str]  # catalog keys offered
    chosen: str | None  # the first placed method of those offered
    params: list[dict] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)


def _value(p: Pipeline | None, key: str, name: str, default):
    """The value the run would use for knob `name` of method `key`; a missing method has no value (`_ABSENT`)."""
    if p is None or key not in p.keys():
        return _ABSENT
    v = p.stage(key).params.get(name)
    return default if v is None else v


_ABSENT = object()


def _own_inputs(p: Pipeline) -> dict:
    return {"campaign": p.campaign, "parent": p.parent, "candidates": dict(p.candidates), "decisions": p.decisions}


def _step_signature(p: Pipeline, key: str, methods: tuple[str, ...]):
    """Everything about a step that changes what it does: which methods are placed, and their effective knobs."""
    if not methods:
        return _own_inputs(p)
    sig = {}
    for m in methods:
        if m in p.keys():
            sig[m] = {x.name: _value(p, m, x.name, x.default) for x in method(m).params}
    return sig


def _home(issue: Issue, table: tuple[tuple[str, str, tuple[str, ...]], ...]) -> int | None:
    """The ONE step an issue is shown on (index into `table`, the `step_table()`), or None for the pipeline as a
    whole: by its stage if that is a placed-able method; else the first step whose method key it quotes; else
    Ligands when it is about the campaign, parent or candidates."""
    if issue.stage is not None:
        for i, (_, _, methods) in enumerate(table):
            if issue.stage in methods:
                return i
        return None
    for i, (_, _, methods) in enumerate(table):
        if any(f"'{m}'" in issue.message for m in methods):
            return i
    if any(w in issue.message for w in ("campaign", "parent", "candidates")):
        return 1
    return None


def pipeline_issues(p: Pipeline, views: list[StepView]) -> list[Issue]:
    """The issues of `p.check()` that landed on no step (shown above the drawing), so each shows exactly once."""
    shown = [x for v in views for x in v.issues]
    out = []
    for x in p.check():
        if x in shown:
            shown.remove(x)
        else:
            out.append(x)
    return out


def steps(p: Pipeline, baseline: Pipeline | None = None, defaults: dict | None = None) -> list[StepView]:
    """The six steps of `p`. `baseline` is the pipeline to compare against (a saved version, the last run);
    `defaults` is `{method_key: {param_name: value}}`, the workspace's defaults, shown beside each knob."""
    defaults = defaults or {}
    issues = p.check()
    table = step_table()
    home = [_home(x, table) for x in issues]
    views: list[StepView] = []
    first_changed: int | None = None
    excited = "excited_states" in p.keys()
    for i, (key, label, methods) in enumerate(table):
        if excited and key in _EXCITED_UNUSED:
            views.append(StepView(key, label, _UNUSED_SUMMARY, "unused", [], [], list(methods), None))
            continue
        if excited:
            label = _EXCITED_LABEL.get(key, label)
            if key == "measure":  # the field-interaction tiers and charge models measure poses: not offered here
                methods = tuple(m for m in methods if m in _EXCITED_MEASURE)
        placed = [m for m in methods if m in p.keys()]
        chosen = placed[0] if placed else None
        here = [x for x, h in zip(issues, home) if h == i]
        if (
            methods == ()
            and not (p.campaign and p.parent and p.candidates)
            and not any(x.level == "error" for x in here)
        ):
            missing = [
                n for n, v in (("campaign", p.campaign), ("parent", p.parent), ("candidates", p.candidates)) if not v
            ]
            here.append(Issue("error", None, "needs " + ", ".join(missing)))
        errors_here = [x for x in here if x.level == "error"]
        changed = baseline is not None and _step_signature(p, key, methods) != _step_signature(baseline, key, methods)
        if changed and first_changed is None:
            first_changed = i
        state: State
        if errors_here:
            state = "needs_input"
        elif changed:
            state = "changed"
        elif first_changed is not None and i > first_changed and (placed or not methods):
            state = "stale"
        elif methods and not placed:
            state = "off"
        else:
            state = "ready"
        offered = chosen or (methods[0] if methods else None)
        params = []
        for m in placed:
            for x in method(m).params:
                now = _value(p, m, x.name, x.default)
                before = _value(baseline, m, x.name, x.default)
                params.append(
                    {
                        "method": m,
                        "name": x.name,
                        "value": now,
                        "default": x.default,
                        "help": x.help,
                        "kind": x.kind,
                        "changed_from": None if before is _ABSENT or before == now else before,
                        "workspace_default": defaults.get(m, {}).get(x.name),
                    }
                )
        views.append(
            StepView(
                key=key,
                label=label,
                summary=method(offered).summary if offered else "",
                state=state,
                inputs=[dict(d) for d in (_EXCITED_INPUTS if excited else _INPUTS).get(key, _INPUTS[key])],
                gives=[dict(d) for d in (_EXCITED_GIVES if excited else _GIVES).get(key, _GIVES[key])],
                methods=list(methods),
                chosen=chosen,
                params=params,
                issues=here,
            )
        )
    return views
