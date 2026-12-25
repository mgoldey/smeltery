"""The ladder a run actually climbed: one row per stage it executed, with the settings that stage ran under.

A run record already says everything needed for this, in three places that nothing joined up:

* `results.funnel` is the ladder itself, in execution order, with each stage's `kind`, the candidates it took and
  the candidates it passed on (and `seconds` for the measuring stage, `unranked` for a cut that refused to order).
* `tiers[]` holds the recorded settings of every tier that ran, by its tier `name` -- the basis, the functional, the
  convergence thresholds, the docking box, the pose count. This is what a stage ran UNDER, as opposed to what the
  config asked for.
* `inputs.<section>` holds the settings of a stage that is not a tier (the pocket, the cut) and `inputs.gates` the
  switches of the gates that are switched on there.

`smeltery.methods.catalog` owns the labels and says which of those a stage's settings live in: a `Method` carries
its `tier`, its config `section` and its `gate_key`. So the join is the catalog's, not a table kept here.

Nothing is inferred. A stage no method owns keeps its own key as its label and reports no settings, and
`settings_from` always says where the values came from, so "no settings recorded" is never read as "no settings".

This is deliberately not `results.stages`, which is the stage-reuse bookkeeping (what was recomputed and what came
out of the store). This is the pipeline as a reader sees it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from smeltery.methods.catalog import ARTEFACTS, Method, catalog

#: Keys of a tier's recorded settings that say what ran rather than how it was configured: the tier's own name, and
#: the library versions a tier stamps into its settings. They are useful provenance and they are not knobs, so they
#: are not shown beside the numbers.
_NOT_A_KNOB = frozenset({"name", "rdkit", "provider_settings"})


@dataclass(frozen=True)
class Setting:
    """One recorded knob of a stage."""

    name: str
    value: Any


@dataclass(frozen=True)
class StoryStage:
    """One stage of the funnel, as it ran."""

    stage: str
    label: str
    kind: str
    candidates_in: int | None
    candidates_out: int | None
    seconds: float | None
    unranked: bool
    role: str | None
    rung: str | None
    settings: list[Setting]
    #: where `settings` was read from: "tiers", "inputs.<section>", "gates", or None when nothing was recorded
    settings_from: str | None
    #: what the stage takes, one entry per artefact its method declares it `needs`, in the catalog's own words
    takes: tuple[str, ...] = ()
    #: what it gives, likewise from `provides`
    gives: tuple[str, ...] = ()
    #: the catalog's one-line summary of the method; "" when no method owns this stage
    summary: str = ""


def _method_for(stage: str, methods: dict[str, Method]) -> Method | None:
    """The catalog method a funnel stage belongs to.

    A stage names itself by its config section as often as by its method key (`poses` is `paired_poses`), and a
    gate names itself by its switch under `[gates]` (`posebusters`), so all four of a method's names are tried in
    the order that makes the most specific one win.
    """
    for attr in ("key", "section", "gate_key", "tier"):
        for m in methods.values():
            if getattr(m, attr) == stage:
                return m
    return None


def _tier_settings(record: dict, tier_name: str) -> dict | None:
    """The recorded settings of the tier called `tier_name`, or None when this run did not run it."""
    for t in record.get("tiers") or []:
        if isinstance(t, dict) and t.get("name") == tier_name:
            return t
    return None


def _flatten(value: Any) -> Any:
    """A setting's value as something a table cell can hold: a nested table becomes `key=value` pairs joined, so a
    docking box or a provider's own settings are readable without a second level of UI."""
    if isinstance(value, dict):
        return ", ".join(f"{k}={_flatten(v)}" for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return ", ".join(str(_flatten(v)) for v in value)
    return value


def _settings_of(record: dict, stage: str, m: Method | None) -> tuple[list[Setting], str | None]:
    """(the stage's recorded settings, where they came from).

    The tier's own recorded settings win over the config's section: they are what the stage ran under, and a tier
    records resolved values (a preset's basis and functional) where the config may have named only the preset.
    """
    if m is not None and m.tier:
        got = _tier_settings(record, m.tier)
        if got is not None:
            rows = [Setting(k, _flatten(v)) for k, v in sorted(got.items()) if k not in _NOT_A_KNOB]
            return rows, "tiers"
    inputs = record.get("inputs") or {}
    if m is not None and m.section:
        got = inputs.get(m.section)
        if isinstance(got, dict) and got:
            return [Setting(k, _flatten(v)) for k, v in sorted(got.items())], f"inputs.{m.section}"
    if m is not None and m.gate_key:
        gates = inputs.get("gates")
        if isinstance(gates, dict) and m.gate_key in gates:
            return [Setting(m.gate_key, gates[m.gate_key])], "gates"
    # A stage with no section, no gate and no tier (electron parity) records nothing, and says so.
    return [], None


def _words(m: Method | None) -> tuple[tuple[str, ...], tuple[str, ...], str]:
    """What a stage takes and gives, in the catalog's words and nobody else's.

    A `Method` declares the artefacts it `needs` and `provides`, and `ARTEFACTS` holds one sentence for each; both
    are checked against each other in `Method.__post_init__`, so every name here has a sentence. A stage no method
    owns takes and gives nothing that the catalog names, which is said as an empty list rather than guessed at from
    the stage's kind: a reader deciding whether to trust a number must not be shown prose the catalog never wrote.
    """
    if m is None:
        return (), (), ""
    return tuple(ARTEFACTS[a] for a in m.needs), tuple(ARTEFACTS[a] for a in m.provides), m.summary


def stages(run: Any) -> list[StoryStage]:
    """Every stage of `run`'s funnel in execution order, each with the settings it ran under.

    `run` is a loaded `smeltery.run_view.Run`. An empty list means the record holds no funnel, which is a record
    written before the funnel existed rather than a run that executed nothing.
    """
    record = run.record
    methods = catalog()
    out: list[StoryStage] = []
    for row in record.get("results", {}).get("funnel") or []:
        if not isinstance(row, dict):
            continue
        key = str(row.get("stage"))
        m = _method_for(key, methods)
        settings, source = _settings_of(record, key, m)
        takes, gives, summary = _words(m)
        seconds = row.get("seconds")
        out.append(
            StoryStage(
                stage=key,
                label=m.label if m is not None else key,
                kind=str(row.get("kind") or ""),
                candidates_in=row.get("candidates_in"),
                candidates_out=row.get("candidates_out"),
                seconds=float(seconds) if isinstance(seconds, (int, float)) else None,
                unranked=bool(row.get("unranked")),
                role=m.role if m is not None else None,
                rung=m.rung if m is not None else None,
                settings=settings,
                settings_from=source,
                takes=takes,
                gives=gives,
                summary=summary,
            )
        )
    return out
