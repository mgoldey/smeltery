"""Lineage: for one candidate's paired ΔΔE, the poses behind it, the steps that ran and what the run recorded about
itself. A join of the run record's own fields; nothing here computes a number.

Naming a candidate is optional. Without one the answer is the run's own half of the same join -- the steps it ran,
their seconds, and what it recorded about itself -- because none of that belongs to a candidate: the stage log is
the run's. A screen that wants the ladder's timings therefore no longer has to name a candidate it does not
otherwise need.
"""

from __future__ import annotations

from itertools import zip_longest
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from smeltery import run_view as R

from . import models as M
from .common import run

router = APIRouter(prefix="/api", tags=["lineage"])


def stage_tier() -> dict[str, str]:
    """{stage name `smeltery run` logs: the tier name it records}, from the registry's `MethodSpec.tier`. A method
    logs under its key, its section (`poses` for paired_poses) or its gate key (`xtb` for gfn2), so each of those
    names maps to its tier. A stage not here records no tier, or is looked up under its own name."""
    from smeltery.methods import registry

    out: dict[str, str] = {}
    for s in registry().values():
        if s.tier is None:
            continue
        for name in {s.key, s.section, s.gate_key} - {None}:
            assert name is not None
            if out.setdefault(name, s.tier) != s.tier:
                raise ValueError(f"stage name {name!r} names two tiers: {out[name]!r} and {s.tier!r}")
    return out


def no_tier() -> frozenset[str]:
    """Stages that are no tier by design: their numbers have no settings to show, so an empty dict is the whole
    truth. Every wired method registered without a tier (`smeltery.methods.registry()`); each logs under its key."""
    from smeltery.methods import registry

    return frozenset(k for k, s in registry().items() if s.wired and s.tier is None)


def _steps(res: dict, tiers: list[dict]) -> tuple[list[M.LineageStep], list[str]]:
    """Steps joined to `rec.tiers` through `stage_tier()`. Settings are None when the stage should have a tier but the
    record has none; that stage is named in the returned `missing` list."""
    by_name = {t.get("name"): t for t in tiers if isinstance(t, dict)}
    tierless = no_tier()
    names = stage_tier()
    steps: list[M.LineageStep] = []
    missing: list[str] = []

    def add(stage: str, kind: str, seconds: float | None) -> None:
        tier = by_name.get(names.get(stage, stage))
        if tier is not None:
            settings: dict[str, Any] | None = dict(tier)
        elif stage in tierless:
            settings = {}
        else:
            settings = None
            missing.append(f"steps.{stage}.settings")
        steps.append(M.LineageStep(stage=stage, kind=kind, seconds=seconds, settings=settings))

    for s in res.get("stages") or []:
        add(s["stage"], s["kind"], s.get("seconds"))
    for f in res.get("funnel") or []:
        if f.get("kind") == "measure":
            add(f["stage"], "measure", f.get("seconds"))
    return steps, missing


class RunLineage(BaseModel):
    """What a run recorded about itself: the steps it ran, their seconds, and its own provenance.

    This is the body `GET /api/runs/{run_id}/lineage` serves when no candidate is named. It is `Lineage` without
    the four fields that belong to a candidate (its mean, its standard error, how many poses stood behind them and
    the poses themselves); everything left is the run's. `candidate` is null and is what tells the two bodies
    apart.
    """

    candidate: None = Field(
        description="always present and always null: this body names no candidate, which is how a reader tells it "
        "from Lineage"
    )
    quantity: str = Field(description="what the cut ranked on: dE_int, or an excited-state run's target_offset_nm")
    unit: str
    parent: str
    paired: bool = Field(description="as in Lineage: False for an excited-state run, whose values are not paired")
    steps: list[M.LineageStep]
    field: M.LineageField | None = Field(description="None for a run whose method has no pocket field")
    engine: dict[str, Any]
    smeltery: dict[str, Any] | None
    digest: str
    started_utc: str | None
    config: M.LineageConfig | None
    calcs: M.LineageCalcs | None
    missing: list[str] = Field(description="items above this run did not record (an older run, or no --out)")


def _recorded(r: Any, steps: list[M.LineageStep], paired: bool) -> dict[str, Any]:
    """The half of a lineage body that belongs to the run rather than to a candidate, and what it did not record."""
    rec: dict[str, Any] = r.record
    res = rec["results"]
    measure = next((s for s in steps if s.kind == "measure"), None)
    provenance = ((measure.settings or {}).get("field") if measure else None) or None
    smeltery = rec.get("smeltery") or None
    config, calcs = res.get("config") or None, res.get("calcs") or None
    missing = [
        name
        for name, absent in (
            ("smeltery", smeltery is None),
            ("config", config is None),
            ("calcs", calcs is None),
            ("field.provenance", paired and provenance is None),
        )
        if absent
    ]
    return {
        "quantity": r.quantity,
        "unit": r.unit,
        "parent": r.parent,
        "paired": paired,
        "steps": steps,
        "field": M.LineageField(n_charges=len(res.get("field") or []), provenance=provenance) if paired else None,
        "engine": dict(rec.get("ferric") or {}),
        "smeltery": smeltery,
        "digest": rec["input_digest"],
        "started_utc": rec.get("started_utc"),
        "config": M.LineageConfig(**config) if config else None,
        "calcs": M.LineageCalcs(**calcs) if calcs else None,
        "missing": missing,
    }


@router.get("/runs/{run_id}/lineage", response_model=M.Lineage | RunLineage)
def run_lineage(request: Request, run_id: str, candidate: str | None = None) -> M.Lineage | RunLineage:
    """One candidate's paired ΔΔE and what made it, or -- with no `candidate` -- what the run recorded about
    itself and the steps it ran, whose seconds are the run's and not any candidate's."""
    r = run(request, run_id)
    rec: dict[str, Any] = r.record
    res = rec["results"]
    paired = not r.has_spectra
    if candidate is None:
        steps, missing = _steps(res, rec.get("tiers") or [])
        got = _recorded(r, steps, paired)
        got["missing"] = missing + got["missing"]
        return RunLineage(candidate=None, **got)
    if candidate not in r.candidates:
        raise HTTPException(status_code=404, detail=f"no candidate {candidate!r} in this run")
    if candidate == r.parent:
        raise HTTPException(status_code=409, detail=f"{candidate!r} is the parent; it has no paired ΔΔE")
    dde = (res.get("paired_ddE") or {}).get(candidate)
    pp = res.get("per_pose") or {}
    quantity = r.quantity  # what this run's cut ranked on, which `paired_ddE` is a difference of
    if dde is None or quantity not in pp.get(candidate, {}) or quantity not in pp.get(r.parent, {}):
        raise HTTPException(status_code=409, detail=f"{candidate!r}: no recorded {quantity} poses or paired ΔΔE")
    if paired:
        try:  # paired by original pose index: after a pairwise drop the parent has poses this analogue does not
            pairs = R.paired_poses(r, candidate, quantity)
        except ValueError as e:
            raise HTTPException(status_code=409, detail=str(e)) from e
        poses = [
            M.LineagePose(pose=t["pose"], value=t["value"], parent_value=t["parent_value"], difference=t["paired"])
            for t in pairs
        ]
    else:  # each molecule's own conformers (smeltery.excited_run): not paired, and rarely as many of one as the other
        poses = [
            M.LineagePose(pose=i, value=v, parent_value=pv, difference=None)
            for i, (v, pv) in enumerate(zip_longest(pp[candidate][quantity], pp[r.parent][quantity]))
        ]
    steps, missing = _steps(res, rec.get("tiers") or [])
    got = _recorded(r, steps, paired)
    got["missing"] = missing + got["missing"]
    return M.Lineage(
        candidate=candidate,
        mean=dde["mean"],
        sem=dde["sem"],
        n=dde["n"],
        poses=poses,
        **got,
    )
