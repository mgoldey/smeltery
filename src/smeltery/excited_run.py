"""`smeltery run` for an excited-state pipeline: a config with `[excited_states]` instead of a pocket.

The pocket funnel (`planning.build_plan` / `run_plan`) ranks analogues by a paired interaction energy in a field.
A dye or quencher campaign ranks them by where they absorb, which needs no pocket, no poses and no field, so it is
its own short path that writes the same run record the viewers read (docs/gui-contract.md):

    campaign = "azo-quenchers"
    parent = "dye-a"

    [candidates]
    dye-a = "..."
    dye-b = "..."

    [excited_states]            # ExcitedStates settings, plus the objective
    target_nm = 520.0           # rank by |lambda_max - target_nm|: closest to the emitter is best
    preset = "tda-b3lyp-svp"
    solvent = "dichloromethane"
    n_roots = 12
    n_conformers = 1
    geometry_optimization = "pbe-svp"
    band = "first"
    f_bright = 0.1

    [cut]
    keep = 2
    z = 2.0

What the record holds, in the contract's terms:

* `per_pose[name]`: every quantity the tier writes per conformer, plus `target_offset_nm` = |lambda_max - target|.
  `results.quantity` names `target_offset_nm` as the quantity the cut ranks on, and `units` gives its unit (nm).
* `paired_ddE[analogue]`: the analogue's mean `target_offset_nm` minus the parent's, so, as for every smeltery run,
  lower is better and the parent sits at 0. The two are NOT paired pose by pose (conformers of different molecules
  share nothing), so `sem` combines the two conformer SEMs and `unpaired_sem` is the same number.
* With one conformer per molecule there is no spread to measure, and `sem` is recorded as 0: the systematic floor
  is then the whole uncertainty. That is the protocol the floor was measured with (one optimised geometry per dye,
  `excited.CALIBRATED_FLOORS`), so the floor already contains the conformer-choice error it cannot see.
* The floor is the tier's own (`systematic_floor("lambda_max_nm")`). It bounds a difference of offsets too: two
  dyes' distances to the target cannot differ by more than their bands do. A tier with no measured floor needs an
  explicit `[cut] floor`, said to be unmeasured in the record, exactly as the pocket funnel does.
* `excited.jsonl` beside the record holds one `smeltery.excited/1` record per molecule (`excited_record`).

No pocket, structure, docking, pose, gate or field section may be combined with `[excited_states]`; nothing here
writes `poses`, `field` or `receptor`, so the 3-D views say the run has no pose output.
"""

from __future__ import annotations

import hashlib
import json
import math
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import excited_record as er
from .config import ConfigError, StageError
from .excited import QUANTITIES, ExcitedStateError, ExcitedStates
from .excited_methods import ExcitedMethodUnavailable
from .funnel import CutResult, cut
from .model import Candidate, Measurement
from .record import RunRecord, input_digest, write_text_atomic


def sha256_of(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def _canonical(smiles: str) -> str:
    from rdkit import Chem

    mol = Chem.MolFromSmiles(smiles)
    return smiles if mol is None else Chem.MolToSmiles(mol)


SECTION = "excited_states"
#: What the cut ranks on, per conformer: the distance of the absorption band from the target, in nm.
SCORE = "target_offset_nm"
BAND = "lambda_max_nm"
#: Top-level keys an excited-state config may hold (`_dir` is added by `load_config`).
ALLOWED = {"campaign", "parent", "candidates", "cut", "run", SECTION, "_dir"}
#: `[excited_states]` keys that are not `ExcitedStates` fields.
OWN_KEYS = {"target_nm"}
#: `ExcitedStates` fields a config may set: exactly the knobs the pipeline editor offers (methods.builtin, a test
#: holds them equal), so every config `smeltery run` accepts opens in Bench. The absorption window stays the tier's
#: default (250-1000 nm) and the weighting uniform; a campaign that needs others scores with `smeltery al run`.
TIER_KEYS = {
    "preset",
    "method",
    "functional",
    "basis",
    "solvent",
    "solvent_response",
    "n_roots",
    "n_conformers",
    "seed",
    "geometry_optimization",
    "band",
    "f_bright",
}


def is_excited(cfg: dict) -> bool:
    return SECTION in cfg


def tier_of(cfg: dict) -> ExcitedStates:
    sec = cfg[SECTION]
    return ExcitedStates(**{k: v for k, v in sec.items() if k not in OWN_KEYS})


def validate(cfg: dict) -> None:
    """The `[excited_states]` rules (called by `config.validate_config` through the method registry)."""
    if SECTION not in cfg:
        return
    sec = cfg[SECTION]
    if not isinstance(sec, dict):
        raise ConfigError(f"[{SECTION}] must be a table")
    others = sorted(k for k in cfg if k not in ALLOWED)
    if others:
        raise ConfigError(
            f"[{SECTION}] ranks by absorption, with no pocket, poses or field; it cannot be combined with "
            f"{', '.join(f'[{k}]' for k in others)}"
        )
    unknown = sorted(set(sec) - TIER_KEYS - OWN_KEYS)
    if unknown:
        raise ConfigError(f"[{SECTION}] has unknown keys {unknown}; known: {sorted(TIER_KEYS | OWN_KEYS)}")
    target = sec.get("target_nm")
    if isinstance(target, bool) or not isinstance(target, (int, float)) or not 0 < target < 5000:
        raise ConfigError(
            f"[{SECTION}] target_nm must be a wavelength in nm (the band the dye should absorb at, e.g. the "
            "emission it quenches): the cut ranks by the distance to it"
        )
    try:
        tier = tier_of(cfg)
    except (ValueError, TypeError) as e:
        raise ConfigError(f"[{SECTION}] {e}") from None
    if BAND not in tier.produces():
        raise ConfigError(f"[{SECTION}] method {tier.method!r} gives no absorption band ({BAND}); it cannot rank")
    if tier.systematic_floor(BAND) is None and "floor" not in cfg.get("cut", {}):
        raise ConfigError(
            f"refusing to cut on {BAND!r}: {tier.method_tier()['id']} has no measured systematic floor "
            f"(docs/tiers/excited_states.md lists the one calculation that has). Set [cut] floor explicitly to "
            "proceed, knowing it is not a measured floor."
        )


@dataclass
class ExcitedPlan:
    cfg: dict
    tier: ExcitedStates
    floor: float
    floor_source: str
    target_nm: float
    candidates: list[Candidate] = field(default_factory=list)

    @property
    def parent(self) -> Candidate:
        return next(c for c in self.candidates if c.name == self.cfg["parent"])

    @property
    def inputs(self) -> dict:
        return {
            "candidates": {c.name: c.smiles for c in self.candidates},
            "parent": self.cfg["parent"],
            "cut": {"keep": self.cfg["cut"]["keep"], "z": self.cfg["cut"].get("z", 2.0)},
            "floor": {"value": self.floor, "source": self.floor_source},
            SECTION: {"target_nm": self.target_nm, "quantity": SCORE, "band": BAND},
        }

    @property
    def tiers(self) -> list[dict]:
        return [{"name": self.tier.name, "method_tier": self.tier.method_tier(), **self.tier.settings()}]

    @property
    def input_digest(self) -> str:
        return input_digest(self.inputs, self.tiers)


def build(cfg: dict) -> ExcitedPlan:
    validate(cfg)
    tier = tier_of(cfg)
    measured = tier.systematic_floor(BAND)
    if measured is not None:
        floor, source = measured, f"tier {tier.name} systematic_floor ({tier.method_tier()['id']})"
    else:
        floor, source = float(cfg["cut"]["floor"]), "config [cut] floor (explicit; the tier's own is unmeasured)"
    cands = [Candidate(n, s) for n, s in cfg["candidates"].items()]
    return ExcitedPlan(cfg, tier, float(floor), source, float(cfg[SECTION]["target_nm"]), cands)


def describe(plan: ExcitedPlan) -> str:
    t = plan.tier
    lines = [
        f"campaign {plan.cfg['campaign']}: {len(plan.candidates)} candidates, parent {plan.cfg['parent']}",
        f"excited states: {t.method_tier()['id']}, {t.n_roots} roots, {t.n_conformers} conformer(s) each",
        f"objective: |{BAND} - {plan.target_nm:g} nm|, lower is better",
        f"floor {plan.floor:g} nm ({plan.floor_source})",
        f"cut: keep {plan.cfg['cut']['keep']}, z {plan.cfg['cut'].get('z', 2.0)}",
        f"cost: {t.estimate_cost(plan.candidates)['basis']}",
        "plan OK (no SCF run)",
        f"input_digest {plan.input_digest}",
    ]
    return "\n".join(lines)


def _finite(x) -> float | None:
    return float(x) if x is not None and math.isfinite(float(x)) else None


def _molecule(c: Candidate) -> Measurement:
    """The candidate's `target_offset_nm` over its conformers. One conformer: sem 0 (module docstring)."""
    offsets = c.per_pose[SCORE]
    if not offsets or not all(math.isfinite(v) for v in offsets):
        raise StageError(
            f"stage '{SECTION}' failed: {c.name} has no absorption band in the window for some conformer "
            f"({BAND} {c.per_pose[BAND]}); it cannot be ranked",
            stage=SECTION,
        )
    if len(offsets) == 1:
        return Measurement(offsets[0], 0.0, 1, tuple(offsets), "nm")
    return Measurement.from_samples(offsets, "nm")


def molecule_upstream(smiles: str, parent_smiles: str | None) -> str:
    """What one molecule's stored output reads besides the tier settings: the molecule, and the parent its record
    names. `smeltery run` and the AL screen (`smeltery.excited_screen`) key a molecule alike, so either reuses the
    other's (`RunStages.measure_item`)."""
    return sha256_of([_canonical(smiles), None if parent_smiles is None else _canonical(parent_smiles)])


def tier_settings(tier: ExcitedStates) -> dict:
    """The settings part of a molecule's stage key: the level of theory and every setting that moves a label."""
    return {"method_tier": tier.method_tier(), "settings": tier.settings()}


def molecule_output(tier: ExcitedStates, c: Candidate, parent_smiles: str | None) -> dict:
    """One molecule through the tier, as the stage store keeps it: its per-conformer values (null for NaN), its
    `smeltery.excited/1` record, and the process CPU seconds it took (what the AL screen prices a molecule at).
    Raises `ExcitedStateError` / `ExcitedMethodUnavailable` as the tier does."""
    t0 = time.process_time()
    tier.run([c], {})
    per_pose = {q: [_finite(v) for v in c.per_pose[q]] for q in tier.produces()}
    record = er.from_candidate(c, tier, parent_smiles=parent_smiles)
    return {"per_pose": per_pose, "record": record, "cpu_s": time.process_time() - t0}


def _compute(plan: ExcitedPlan, c: Candidate) -> dict:
    try:
        return molecule_output(plan.tier, c, plan.parent.smiles)
    except (ExcitedStateError, ExcitedMethodUnavailable) as e:
        raise StageError(f"stage '{SECTION}' failed: {e}", stage=SECTION) from e


def run(
    plan: ExcitedPlan, out_dir: Path, config_info: dict | None = None, stages=None
) -> tuple[Path, RunRecord, CutResult]:
    """Compute every candidate, cut, and write `run-<digest12>.json` and `excited.jsonl` into `out_dir`.

    `stages` (`smeltery.reuse.RunStages`, as for every `smeltery run`): each molecule is one item of the measurement
    (`RunStages.measure_item`), stored in the stage store as soon as it is computed and reused by any later run with
    the same molecule, parent, tier settings and code identity, so a run that fails on one molecule (memory, a
    killed worker) resumes from the next. The cut is digested as in the funnel, and `results.reuse` says what was
    reused."""
    tier, target = plan.tier, plan.target_nm
    settings = tier_settings(tier)
    t0 = time.perf_counter()
    records = []
    for c in plan.candidates:
        if stages is None:
            got = _compute(plan, c)
        else:  # the record names the parent, so the parent is part of what the molecule's output depends on
            upstream = molecule_upstream(c.smiles, plan.parent.smiles)
            got = stages.measure_item(SECTION, c.name, upstream, settings, lambda c=c: _compute(plan, c))
        c.per_pose.update({q: [math.nan if v is None else v for v in vs] for q, vs in got["per_pose"].items()})
        records.append({**got["record"], "name": c.name})
    for c in plan.candidates:
        c.per_pose[SCORE] = [abs(v - target) for v in c.per_pose[BAND]]
    seconds = time.perf_counter() - t0
    per_mol = {c.name: _molecule(c) for c in plan.candidates}
    p = per_mol[plan.parent.name]
    analogues = [c.name for c in plan.candidates if c.name != plan.parent.name]
    deltas = {}
    for name in analogues:
        a = per_mol[name]
        sem = math.hypot(a.sem, p.sem)
        deltas[name] = Measurement(a.mean - p.mean, sem, min(a.n, p.n), (a.mean - p.mean,), "nm")
    z = float(plan.cfg["cut"].get("z", 2.0))
    res = cut(deltas, keep=int(plan.cfg["cut"]["keep"]), z=z, floor=plan.floor)
    units = {**QUANTITIES, SCORE: "nm"}
    results = {
        "quantity": SCORE,
        "candidate_order": [c.name for c in plan.candidates],
        "paired_ddE": {
            n: {"mean": m.mean, "sem": m.sem, "n": m.n, "per_pose": list(m.per_pose)} for n, m in deltas.items()
        },
        "unpaired_sem": {n: m.sem for n, m in deltas.items()},
        "cut": {"groups": res.groups, "survivors": res.survivors, "unranked": res.unranked_at_boundary},
        "funnel": [
            {
                "stage": SECTION,
                "kind": "measure",
                "candidates_in": len(plan.candidates),
                "candidates_out": len(plan.candidates),
                "seconds": seconds,
            },
            {
                "stage": "cut",
                "kind": "rank",
                "candidates_in": len(analogues),
                "candidates_out": len(res.survivors) if res.survivors is not None else len(analogues),
                "unranked": res.unranked_at_boundary,
            },
        ],
        "per_pose": {
            c.name: {q: [_finite(v) for v in c.per_pose[q]] for q in (*tier.produces(), SCORE)} for c in plan.candidates
        },
        "units": units,
        "excited_records": {"file": er_file(), "n": len(records)},
    }
    if stages is not None:
        stages.cut(plan, results)
        summary = stages.summary()
        if summary is not None:  # only with a stage store, as for every smeltery run
            results["reuse"] = summary
    if res.notes:
        results["cut"]["notes"] = res.notes
    if config_info is not None:
        results["config"] = config_info
    rec = RunRecord(plan.cfg["campaign"], plan.inputs, plan.tiers, results)
    out_dir.mkdir(parents=True, exist_ok=True)
    er.write_jsonl(out_dir / er_file(), records)
    path = out_dir / f"run-{rec.input_digest[:12]}.json"
    write_text_atomic(path, rec.to_json())
    return path, rec, res


def er_file() -> str:
    return "excited.jsonl"


def format_table(plan: ExcitedPlan, rec: RunRecord, res: CutResult) -> str:
    r = rec.results
    lines = [f"{'candidate':24s} {BAND:>14s} {SCORE:>17s}  vs parent"]
    for name in r["candidate_order"]:
        band = [v for v in r["per_pose"][name][BAND] if v is not None]
        off = [v for v in r["per_pose"][name][SCORE] if v is not None]
        mean = sum(band) / len(band) if band else float("nan")
        omean = sum(off) / len(off) if off else float("nan")
        d = r["paired_ddE"].get(name)
        vs = "parent" if d is None else f"{d['mean']:+7.1f} ± {d['sem']:.1f} nm"
        lines.append(f"{name:24s} {mean:11.1f} nm {omean:14.1f} nm  {vs}")
    verdict = (
        f"keep={rec.inputs['cut']['keep']}: UNRANKED, the boundary falls inside a tie group"
        if res.unranked_at_boundary
        else f"survivors={res.survivors}"
    )
    lines.append(f"\ncut (target {plan.target_nm:g} nm, floor {plan.floor:g} nm, z={res.z:g}): {verdict}")
    lines.append(f"groups: {res.groups}")
    return "\n".join(lines)
