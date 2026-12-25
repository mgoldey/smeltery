"""Per-SCF reuse: an SCF leg is skipped when an identical leg was already computed, by any run, into any OUT.

`smeltery.reuse` reuses a whole measurement stage, keyed by `plan_digest`, a digest over EVERY candidate's poses.
One candidate more (an active-learning iteration: the reference plus a new batch) is another key, so the reference's
SCFs ran again on every iteration, and a measurement interrupted in one run directory was lost to a resubmission into
another. This module narrows the key to the unit that is actually computed: one SCF of one leg of one pose.

**The key of a leg** (`ScfReuse.key`) is the sha256 of exactly what decides its result, and nothing else:

    molecule       the molecule as the engine reads it: the xyz text the tier hands ferric (its comment line, which
                   names the candidate and the pose, included) and the net formal charge it is scored at
    point_charges  a field leg's charges, [q, x, y, z] in Angstrom (the plan's field); none for the vacuum leg, so a
                   vacuum leg is reused across pockets
    rung           the rung of the remedy ladder (0 without one)
    method         the tier's name and `settings()` (basis, thresholds, the whole remedy ladder, functional, ...),
                   without the field's provenance: the charges themselves are in the key
    engines, task  the engines the tier declares it drives, each by what names its build (a binary by its sha256, a
                   package by its verified version or commit), and the task it asks them for. A leg computed under
                   one xtb is not served under another.
    identity       what the leg runs on besides smeltery's own code, `reuse.base_identity()`: Python, numpy, RDKit
                   and ferric's build. Its refusal is the stage store's (`reuse.refusal`), now asked of every
                   declared engine: a dirty or unverified build is never reused and never stored.

**Smeltery's own code is not hashed into the key.** It was, through `reuse.identity()`, so every edit anywhere in the
package -- a CLI flag, a Bench view -- emptied the per-SCF store. The key carries `code: TRACED` and the entry keeps
the sha256 of the files that ran (`smeltery.code_trace`), taken from the measurement's own open trace
(`RunStages.traced_files`): everything that ran before a leg finished is a SUPERSET of what that leg depended on, and
nothing that runs after it can have influenced it, so the manifest is honest without tracing each leg on its own.

**A leg that did not converge is kept and never served.** It is stored with its outcome (`reuse.OK` or why not), so
the remedy ladder still replays it inside the run it belongs to (the run's own checkpoint), while a later run
recomputes it rather than inheriting one bad afternoon forever.

Not in the key: the other candidates, the run, its OUT, its config file. So a run with one candidate more, a
resubmission into a new run directory, and an active-learning iteration all reuse every leg they share with any
earlier run in the same store, and compute only the rest.

**The store** is the stage store's (`reuse.StageStore`, same entry format, integrity checks and first-writer-wins
writes), in its `scf/` directory: `<stage store>/scf/<k[:2]>/<k>.json`. An entry's output is the tier's own calc log
line without the candidate and pose (the key carries the molecule), so a reused line is the line first logged, with
this run's candidate and pose put back; its `seconds` are the original computation's. A leg is stored the moment it
finishes, so a kill loses only the SCF that was running.

**Where it sits.** `ScfReuse` stands in the tier's `ctx["checkpoint"]` (`smeltery.checkpoint.ScfCheckpoint`'s
`get`/`put`): the run's own checkpoint (OUT/calcs.partial.jsonl) is asked first, then the store; a leg the tier runs
is put in both. A reused leg is also appended to the checkpoint, so OUT/progress.json counts it as done. The stage
store is still asked first for the whole measurement (`reuse.RunStages.measure`); only on a miss does the tier run and
ask for legs.

**Recorded.** `summary()` goes into the run record's `results.reuse.scf` (so `ext.smeltery.reuse.scf` in the core
record): how many legs were computed and stored, and every reused leg with its key and where it was first computed
(`reused_from`: the entry's digest, the run id and run directory, and when). Only the measurement tiers whose `run`
logs each SCF through the checkpoint (`reuse.CACHEABLE_TIERS`) take part; any other tier runs as before.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path

from . import code_trace, engines
from .reuse import CACHEABLE_TIERS, OK, TRACED, StageStore, _plain, declared_engines, declared_task, now, sha

LEG_SCHEMA = "smeltery.scf-leg/1"
SUMMARY_SCHEMA = "smeltery.scf-reuse/1"
#: Under the stage store's root.
SCF_DIR = "scf"
#: The legs a field tier logs through its checkpoint.
LEGS = ("vacuum", "field")
#: The calc log line's own fields that name the candidate and pose; the key carries the molecule instead.
_WHO = ("candidate", "pose")


def leg_store(stage_store: StageStore) -> StageStore:
    """The leg store inside a stage store."""
    return StageStore(Path(stage_store.root) / SCF_DIR)


def leg_outcome(row: dict) -> str:
    """What kind of result one calc-log line is: `reuse.OK` only when the SCF converged. A non-converged rung and a
    leg the clock ended are kept with their class and never served (`reuse.StageStore.get_traced`)."""
    if row.get("outcome") and str(row["outcome"]) != OK:
        return str(row["outcome"])  # the Temporal path already classes a leg ("timeout", "not_converged")
    return OK if row.get("converged") else "not_converged"


def _default_label(candidate: str, pose: int) -> str:
    from .tiers import pose_label

    return pose_label(candidate, pose)


def _default_charge(smiles: str) -> int:
    from .tiers import net_charge

    return net_charge(smiles)


class ScfReuse:
    """One run's per-SCF reuse, in the shape of its SCF checkpoint (`get(candidate, pose, leg, rung)`, `put(row)`).

    `plan`: the built plan (its tier, field and candidates). `checkpoint`: the run's `ScfCheckpoint`, or None.
    `stages`: the run's `reuse.RunStages`, whose store, identity and refusal this follows. `label_of`/`charge_of`:
    the tier's own `pose_label` and `net_charge` unless given (tests)."""

    def __init__(
        self,
        plan,
        checkpoint,
        stages,
        *,
        cacheable: bool | None = None,
        label_of: Callable[[str, int], str] | None = None,
        charge_of: Callable[[str], int] | None = None,
    ) -> None:
        self.checkpoint = checkpoint
        self.stages = stages
        self.tier = plan.tier
        self.field = plan.field
        self.candidates = {c.name: c for c in plan.candidates}
        if cacheable is None:
            cacheable = self.tier.name in CACHEABLE_TIERS and type(self.tier).__module__ == "smeltery.tiers"
        self.engines = declared_engines(self.tier)
        self.task = declared_task(self.tier)
        engine_why = engines.refusal(self.engines)
        if engine_why:
            cacheable = False
        self.store = None if stages.store is None else leg_store(stages.store)
        # A stage asked to run again has to run: serving its legs from the leg store would recompute nothing, so
        # the comparison it exists for would be a cached number against itself.
        recomputed = self.tier.name in stages.recompute
        self.enabled = bool(stages.enabled and cacheable and self.store is not None and not recomputed)
        self.why_not = (
            stages.why_not
            or engine_why
            or ("this run was asked to run this stage rather than serve it" if recomputed else None)
            or (None if cacheable else f"{self.tier.name} does not log its SCFs leg by leg, so none is reused")
        )
        self._label = label_of or _default_label
        self._charge = charge_of or _default_charge
        self._charges: dict[str, int] = {}
        self.reused: list[dict] = []
        self.computed = 0
        self.stored = 0
        #: The manifest the last leg was stored with: every leg of one run shares it, so a lookup is a stat.
        self._code_sig: dict | None = None

    # -- the key

    def _point_charges(self) -> list[list[float]]:
        return [[float(q.q), *(float(v) for v in q.xyz_ang)] for q in self.field]

    def _method(self) -> dict:
        s = _plain(self.tier.settings())
        s.pop("field", None)  # provenance of the charges, which are in the key themselves
        return {"tier": self.tier.name, "settings": s}

    def key(self, candidate: str, pose: int, leg: str, rung: int = 0) -> tuple[str, dict]:
        """(the leg's key, the document it is the sha256 of)."""
        c = self.candidates[candidate]
        if candidate not in self._charges:
            self._charges[candidate] = int(self._charge(c.smiles))
        xyz = c.poses[int(pose)].to_xyz(self._label(candidate, int(pose)))
        doc = {
            "schema": LEG_SCHEMA,
            "molecule": {"xyz": xyz, "charge": self._charges[candidate]},
            "point_charges": None if leg == "vacuum" else self._point_charges(),
            "rung": int(rung),
            "method": self._method(),
            "engines": engines.key_identities(self.engines),
            "task": self.task,
            "identity": self.stages.base,
            "code": TRACED,
        }
        return sha(doc), doc

    def _code(self) -> dict:
        """The manifest a leg is stored with: the files the measurement has run so far, or -- with no open trace
        (a caller that runs a leg outside `RunStages.measure`) -- the whole package, never a partial set."""
        ran = self.stages.traced_files
        return code_trace.manifest_or_whole(set(ran) if ran is not None else None)

    def _keyable(self, candidate: str, leg: str) -> bool:
        return self.enabled and leg in LEGS and candidate in self.candidates

    # -- the checkpoint's interface

    def get(self, candidate: str, pose: int, leg: str, rung: int = 0) -> dict | None:
        """The finished line of this SCF: the run's own checkpoint's, else an identical leg's from the store (this
        run's candidate and pose put back), else None (the tier runs it and `put`s it)."""
        if self.checkpoint is not None:
            row = self.checkpoint.get(candidate, pose, leg, rung)
            if row is not None:
                return row
        if not self._keyable(candidate, leg):
            return None
        key, _doc = self.key(candidate, pose, leg, rung)
        hit = self.store.get_traced(key, self._code_sig) if self.store is not None else None
        if hit is None or not isinstance(hit.output.get("row"), dict):
            return None
        row = {"candidate": candidate, "pose": int(pose), **hit.output["row"]}
        self.reused.append(
            {
                "candidate": candidate,
                "pose": int(pose),
                "leg": leg,
                "rung": int(rung),
                "digest": key,
                "reused_from": {"digest": hit.key, **hit.origin},
            }
        )
        if self.checkpoint is not None:  # done, as far as OUT's progress is concerned
            self.checkpoint.put(dict(row))
        return row

    def put(self, row: dict) -> None:
        """One SCF the tier ran: into the run's checkpoint, and into the store under its key."""
        if self.checkpoint is not None:
            self.checkpoint.put(row)
        self.computed += 1
        candidate, leg = str(row.get("candidate")), str(row.get("leg"))
        if not self._keyable(candidate, leg):
            return
        key, doc = self.key(candidate, int(row["pose"]), leg, int(row.get("rung", 0)))
        output = {"row": _plain({k: v for k, v in row.items() if k not in _WHO})}
        origin = {
            "run_id": self.stages.run_id,
            "run_dir": None if self.stages.out_dir is None else str(self.stages.out_dir),
            "at": now(),
        }
        self._code_sig = code = self._code()
        try:
            if self.store.put(key, doc, "scf-leg", output, origin, code, leg_outcome(row)):
                self.stored += 1
        except OSError as e:  # a full disk must not cost the run its SCF: it only loses the reuse
            print(f"warning: SCF {candidate} pose {row.get('pose')} {leg} not stored for reuse: {e}", file=sys.stderr)

    def __getattr__(self, name: str):
        """Anything else a caller asks of the checkpoint (`n_reusable`, `write_progress`) is the checkpoint's."""
        checkpoint = self.__dict__.get("checkpoint")
        if checkpoint is None:
            raise AttributeError(name)
        return getattr(checkpoint, name)

    # -- the record

    def summary(self) -> dict:
        """`results.reuse.scf`."""
        return {
            "schema": SUMMARY_SCHEMA,
            "enabled": self.enabled,
            "why_not": self.why_not,
            "computed": self.computed,
            "stored": self.stored,
            "reused": len(self.reused),
            "legs": [dict(e) for e in self.reused],
        }


def attach(plan, checkpoint, stages) -> ScfReuse | None:
    """The run's per-SCF reuse, standing in for `checkpoint`; None when the run has no stage store (nothing to reuse
    from, and the record keeps its shape)."""
    if stages is None or stages.store is None:
        return None
    return ScfReuse(plan, checkpoint, stages)
