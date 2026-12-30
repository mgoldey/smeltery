"""Stage reuse: a resubmitted campaign reuses the stages an identical earlier run already completed.

**What is a stage, and which ones are reused.** A run is the funnel's stages in order: the ones before the
measurement (structure, docking, poses, pocket, parity, the gates), the measurement tier, the cut, then any analyses.

* Before the measurement: recomputed every run. Their output is geometry and files the run builds deterministically
  from its inputs; it is not cached, but it is digested (`plan_digest`: every candidate's poses, the per-pose values
  the gates recorded, the point charges and their provenance), and that digest is the measurement's upstream.
* The measurement tier (`FieldInteraction`, `FieldDftInteraction`: the SCFs, where the time goes): cached and reused.
  Its output is every candidate's per-pose values it set and its calc log (one line per SCF).
* A measurement made item by item (`measure_item`: an `[excited_states]` run's molecules, `smeltery.excited_run`):
  each item cached and reused on its own, stored as soon as it completes, so a run that fails on one item reuses
  every item before it. An item's upstream is what its output reads besides the settings (a molecule's canonical
  SMILES and the parent's, which its record names).
* The cut: recomputed (it is arithmetic on the measurement, cheaper than a lookup), digested for the record.
* An analysis: cached and reused, unless it builds fields of its own with an external program (`extra_fields`:
  `[charge_sensitivity]` runs pdb2pqr, whose build smeltery cannot verify), which is recomputed every run.

**The digest of a stage** (its key) is the sha256 of `{stage, kind, upstream, settings, identity}`:

    upstream   the measurement: `plan_digest`. An analysis: the digest of everything it can read (the record's
               inputs, tiers and results so far, timings and file paths dropped), which covers the measurement's
               output, the cut, and every earlier analysis. So a change upstream invalidates that stage and every
               stage after it, and nothing before it.
    settings   the tier's `settings()` (basis, convergence, remedies, field provenance ...) or the analysis's section.
    identity   the code that computes it (`identity`): a sha256 over smeltery's own source files, the Python and
               numpy versions, and ferric's build (its commit or index version).

**A per-item measurement is keyed by the code that ran, not the whole package.** For `measure_item` the identity
in the key is `base_identity` (Python, numpy, RDKit, ferric's build), and smeltery's part is checked instead: the
item's `run()` is traced (`smeltery.code_trace`), the entry stores the sha256 of every smeltery source file that ran
and of the modules those import directly, and the entry is reused only while those files are unchanged. An edit to
code the item never ran (a CLI flag, a report, a new module) keeps it reusable; an edit to code it ran does not.
Entries made by other code stay in the store beside the new one (`<key>.<code digest>.json`), so going back to that
code reuses them again. Excited-state molecules store their optimized geometry as an item of its own
(`excited_run.geometry_reuse`), which every excited-state method on that molecule shares. Entries keyed by the
whole-package identity are carried over only by `adopt_items`, after one of them is recomputed and agrees.

**What counts as identical, and when nothing is reused.** Reuse is ON only when every part of the identity is
verified (`refusal`): ferric's identity must be VERIFIED (a `ferric.__build__` stamp, a git install, or an index
release) and NOT dirty. A dirty ferric build, or one only inferred from a checkout, is never reused and never stored:
its commit does not say what was built. smeltery's own identity is the sha256 of its source files, so an edited
(dirty) smeltery is reusable exactly when its source bytes are identical, and a one-byte change invalidates. A
different ferric build (another commit, another stamp) is another key: nothing is reused across builds.

**The store** (`StageStore`) is per workspace, content-addressed: `ROOT/.smeltery/stages/<k[:2]>/<k>.json`, one
file per stage key. It is written by a local campaign job (`smeltery.jobs`, under the job root) and by
`smeltery run --stage-cache DIR` (or `SMELTERY_STAGE_CACHE`); a plain run without either neither reads nor writes
one. Prior run directories are not searched: they live anywhere, can be moved, edited or deleted, and a run
directory holds no per-stage output in a reusable form. An entry holds the key's own document, the output, the
output's sha256 and where it came from (run_id, run directory, when). It is written whole to a temporary file,
fsync'd, then hard-linked into place: the link fails if the entry exists, so concurrent writers never interleave
and the first complete entry wins (every writer of one key computed the same output). A read re-derives the key
from the stored document and the sha256 from the stored output; an entry that fails either check is renamed aside
(`*.corrupt-<pid>`), reported, and recomputed: never trusted.

**Recorded honestly.** A run with a store writes `results.reuse` in its run record (mapped to `ext.smeltery.reuse`
in the core record, and per stage into `steps/NN-<stage>/stage.json`): for every stage its digest, upstream and
output digests, and `reused` with `reused_from` (the run, its directory, the entry's digest and time) when it was
reused. A reused stage's output is the stored output itself, so the run record, calcs.jsonl and the pose files are
byte-identical to the run that computed it, except this provenance and the run's timestamps and wall-clock times.

**Progress and cancellation.** OUT/stages.partial.jsonl gets one line per stage as it completes (fsync'd): what a
cancelled or failed job's record lists as completed (`ext["smeltery.job"].stages_completed`, `smeltery.jobs.settle`).
A stage is stored only once it has completed, so a cancel that lands mid-tier leaves every completed stage reusable
and the interrupted one not. The file is removed when the run record is written.

**With the per-SCF checkpoint** (`smeltery.checkpoint`, OUT/calcs.partial.jsonl): the two layers nest. The stage
store is consulted first, across runs, for a whole completed stage; on a miss the measurement runs with the
checkpoint, which resumes an interrupted measurement of the same OUT leg by leg; once it completes, the stage is
stored. So a crash mid-measurement costs only the unfinished SCFs on a rerun into the same OUT, and a resubmission
into a new OUT after the measurement finished costs none.
"""

from __future__ import annotations

import contextlib
import dataclasses
import functools
import hashlib
import json
import math
import os
import platform
import sys
import uuid
from collections.abc import Iterable
from pathlib import Path

from . import code_trace, engines, liveness
from .record import utc_now

SCHEMA = "smeltery.stage/1"
REUSE_SCHEMA = "smeltery.reuse/1"
#: Under a workspace root (the job backend's): the stage store.
STORE_DIR = Path(".smeltery") / "stages"
#: The stage store for `smeltery run`, when `--stage-cache` is not given.
ENV = "SMELTERY_STAGE_CACHE"
#: OUT/<this>: one line per completed stage, while the run is live.
PROGRESS = "stages.partial.jsonl"
#: Measurement tiers whose `run` sets only per-pose values and `calc_log` (and the field provenance build_plan already
#: set): their output can be stored and put back. Any other measure hook is recomputed.
CACHEABLE_TIERS = ("field_interaction", "field_dft_interaction")
WHY_PLAN = "recomputed every run: geometry and files built from the inputs; digested as the measurement's upstream"
WHY_CUT = "recomputed every run: arithmetic on the measurement, cheaper than a lookup"


def canonical(obj) -> bytes:
    """The bytes a digest is taken over: sorted keys, no whitespace; NaN spelled as JSON's NaN token."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=_default, allow_nan=True).encode()


def sha(obj) -> str:
    return hashlib.sha256(canonical(obj)).hexdigest()


now = utc_now  # `smeltery.record.utc_now`: TIME_FORMAT in UTC


# ---- identity --------------------------------------------------------------------------------------------------


@functools.lru_cache(maxsize=1)
def source_digest() -> str:
    """sha256 over smeltery's own source: every .py file of the package, by relative path and bytes."""
    root = Path(__file__).resolve().parent
    h = hashlib.sha256()
    for p in sorted(root.rglob("*.py")):
        rel = p.relative_to(root).as_posix()
        if "__pycache__" in rel:
            continue
        h.update(rel.encode() + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()


def identity() -> dict:
    """The code identity a stage's output depends on (see the module docstring)."""
    from .record import ferric_identity

    f = ferric_identity()
    try:
        import numpy

        np_version = numpy.__version__
    except ImportError:  # pragma: no cover - numpy is a core dependency
        np_version = None
    return {
        "smeltery_source_sha256": source_digest(),
        "python": platform.python_version(),
        "numpy": np_version,
        "ferric": {
            "version": f.get("version"),
            "commit": f.get("commit"),
            "dirty": f.get("dirty"),
            "provenance": f.get("provenance"),
        },
    }


def base_identity() -> dict:
    """The identity of what a per-item measurement runs on besides smeltery's own code: Python, numpy, RDKit (it
    embeds the conformers) and ferric's build. smeltery's part is the traced code manifest each entry carries
    (`measure_item`, `smeltery.code_trace`)."""
    ident = dict(identity())  # a copy: the caller may hand back the same dict every time
    ident.pop("smeltery_source_sha256", None)
    try:
        import rdkit

        ident["rdkit"] = rdkit.__version__
    except ImportError:  # pragma: no cover - RDKit is a core dependency
        ident["rdkit"] = None
    return ident


#: Marks a key whose smeltery code is checked against the entry's traced manifest, not hashed into the key.
TRACED = "traced/1"
#: An entry's outcome class. Only `ok` is served: a leg that did not converge and a leg the clock ended are real
#: results, kept and reported, but serving one forever is how a cache turns a bad afternoon into a permanent answer.
OK = "ok"
#: `code` of an entry adopted from the whole-package identity: valid while the WHOLE package is unchanged, exactly
#: as strong as the entry it came from and no stronger (`adopt_stages`).
WHOLE_PACKAGE = "whole-package"


def declared_engines(stage_obj) -> tuple[str, ...]:
    """The engines a stage declares it drives (`engines`, a tuple or a method), in name order. An engine outside
    `smeltery.engines.ENGINES` is a typo, not a new engine, and raises."""
    got = getattr(stage_obj, "engines", None)
    if callable(got):
        # A method, because which engine a tier drives can follow from how it was built (a force field's backend, a
        # docking provider). Read off the CLASS it is unbound and cannot answer: the catalog asks an instance.
        got = got() if getattr(got, "__self__", None) is not None else ()
    names = tuple(sorted(set(got or ())))
    unknown = [n for n in names if n not in engines.ENGINES]
    if unknown:
        who = getattr(stage_obj, "name", type(stage_obj).__name__)
        raise ValueError(f"{who}: unknown engine(s) {unknown}; one of {list(engines.known())}")
    return names


def block_identities(stage_objs) -> tuple[list[dict], dict[str, dict]]:
    """What a run records about the blocks it ran: one `{stage, task, engines}` row per stage, in order, and
    `{engine: what names its build}` for every engine any of them declared.

    This is the half of a block's identity that is NOT its parameters. It is deliberately kept out of the record's
    `tiers` list, whose settings are hashed into `input_digest`: a version string there would move every run's
    identity on every upgrade of an engine, which is a different claim from "this run drove that build"."""
    rows, names = [], set()
    for obj in stage_objs:
        declared = declared_engines(obj)
        names |= set(declared)
        rows.append(
            {
                "stage": getattr(obj, "name", type(obj).__name__),
                "task": declared_task(obj),
                "engines": list(declared),
            }
        )
    return rows, engines.identities(names)


def declared_task(stage_obj) -> str | None:
    """The task a stage declares it asks its engines for (`task`), checked against `smeltery.engines.TASKS`."""
    task = getattr(stage_obj, "task", None)
    engines.check_task(task, getattr(stage_obj, "name", type(stage_obj).__name__))
    return task


def refusal(ident: dict, engine_names=()) -> str | None:
    """Why stages of this identity may not be reused or stored; None when they may.

    ferric is asked first, because every run carries it. Then the same question is asked of each DECLARED engine
    (`smeltery.engines.refusal`): a build that cannot be named cannot key a result. An engine whose version string
    verifies nothing is still cacheable through the sha256 of its binary; an engine that is absent, unreadable or
    installed by a channel that rebuilds one version is not. A stage declaring no engine beyond ferric is unaffected.
    """
    f = ident.get("ferric") or {}
    if f.get("dirty") is not False:
        state = "dirty" if f.get("dirty") else "of unknown cleanliness"
        return f"ferric's build is {state}: its commit does not say what was built, so no stage is reused or stored"
    if not str(f.get("provenance") or "").startswith("VERIFIED"):
        return f"ferric's build is not verified ({f.get('provenance')}), so no stage is reused or stored"
    if not (f.get("commit") or f.get("version")):
        return "ferric's build names neither a commit nor a version, so no stage is reused or stored"
    return engines.refusal(engine_names)


# ---- digests of what a stage sees --------------------------------------------------------------------------------


def _default(o):
    """numpy scalars and arrays as the Python values they hold; anything else by its text."""
    for attr in ("tolist", "item"):
        if hasattr(o, attr):
            return getattr(o, attr)()
    return str(o)


def _plain(x):
    return json.loads(json.dumps(x, default=_default, allow_nan=True))


def plan_digest(plan) -> str:
    """The output of every stage before the measurement, as the measurement sees it: candidates, their poses (exact
    coordinates), the per-pose values recorded so far, flexible-receptor text, the pose gate's verdicts, the point
    charges and their provenance. No file paths: two run directories of one config give one digest."""
    import numpy as np

    def report(r):
        if r is None:
            return None
        failures = r.failures() if hasattr(r, "failures") else None
        return {"all_passed": bool(getattr(r, "all_passed", False)), "failures": _plain(failures)}

    doc = {
        "parent": plan.parent.name,
        "candidates": [
            {
                "name": c.name,
                "smiles": c.smiles,
                "poses": [
                    {"symbols": list(p.symbols), "coords": np.asarray(p.coords_ang, dtype=float).tolist()}
                    for p in c.poses
                ],
                "per_pose": _plain(c.per_pose),
                "receptor_flex": list(c.receptor_flex),
                "pose_report": report(c.pose_report),
            }
            for c in plan.candidates
        ],
        "field": [[float(q.q), *(float(v) for v in q.xyz_ang)] for q in plan.field],
        "field_provenance": _plain(getattr(plan.field, "provenance", None)),
    }
    return sha(doc)


_PATHLIKE = ("file", "copy", "path")


def _timeless(x):
    """A record's results as an analysis may read them, without wall-clock times or file paths (a path names the run
    directory; the sha256 beside it names the content), and without the bookkeeping that says where this run came
    from or what it reused. An analysis reads the same numbers whether the run was forked from another or launched
    by hand, so `lineage` is left out for the same reason `reuse` is: keeping it would give two identical runs two
    different keys, and a fork would then invalidate every analysis of its parent."""
    if isinstance(x, dict):
        return {
            k: (None if k in _PATHLIKE and isinstance(v, str) else _timeless(v))
            for k, v in x.items()
            if k not in ("seconds", "structure_fetch", "stages", "reuse", "lineage")
        }
    if isinstance(x, list | tuple):
        return [_timeless(v) for v in x]
    return x


def visible_digest(rec) -> str:
    """What an analysis can read when it starts: the record's inputs, tiers and results so far."""
    return sha({"inputs": _plain(rec.inputs), "tiers": _plain(rec.tiers), "results": _timeless(_plain(rec.results))})


# ---- the store -------------------------------------------------------------------------------------------------


def _served(entry: Entry | None) -> Entry | None:
    """An entry a lookup may hand back: a terminal one. A non-terminal entry stays in the store, is listed by
    `entries` and `smeltery cache status`, and is recomputed."""
    if entry is None or entry.terminal:
        return entry
    print(
        f"stage store entry {entry.key[:12]} for {entry.stage} is {entry.outcome}, not a measurement: recomputing",
        file=sys.stderr,
    )
    return None


@dataclasses.dataclass(frozen=True)
class Entry:
    key: str
    stage: str
    output: dict
    output_digest: str
    origin: dict  # {"run_id", "run_dir", "created_at"}
    code: dict | None = None  # a traced entry's {source file: sha256}; None for a whole-package entry
    key_doc: dict | None = None
    outcome: str = OK  # `OK`, or why this result is not terminal ("not_converged", "timeout", ...)

    @property
    def terminal(self) -> bool:
        return self.outcome == OK


class StageStore:
    """The content-addressed stage store (see the module docstring for its layout and its write and read rules)."""

    def __init__(self, root: str | os.PathLike[str]) -> None:
        self.root = Path(root).expanduser().resolve()

    def path(self, key: str) -> Path:
        return self.root / key[:2] / f"{key}.json"

    def traced_path(self, key: str, code: dict) -> Path:
        return self.root / key[:2] / f"{key}.{sha(code)[:16]}.json"

    def get(self, key: str) -> Entry | None:
        """The verified, TERMINAL entry of `key`, or None. A corrupt entry is set aside, reported on stderr, and is a
        miss; a non-terminal one (a leg that did not converge, one the clock ended) is kept and is a miss."""
        return _served(self._read(self.path(key), key))

    def get_traced(self, key: str, prefer: dict | None = None) -> Entry | None:
        """The verified, terminal entry of `key` whose traced code is the code on disk now, or None. An entry made by
        other code is left in place (that code may come back) and is a miss; a corrupt one is set aside, as by `get`.

        `prefer` is a code manifest to try by name before scanning the bucket: every leg of one run shares one
        manifest, so after the first entry the lookup is a single stat instead of a directory listing."""
        if prefer is not None:
            got = self._read(self.traced_path(key, prefer), key, traced=True)
            if got is not None and code_trace.matches(got.code or {}):
                return _served(got)
        for p in sorted(self.root.glob(f"{key[:2]}/{key}.*.json")):
            got = self._read(p, key, traced=True)
            if got is not None and code_trace.matches(got.code or {}):
                return _served(got)
        return None

    def _read(self, p: Path, key: str, traced: bool = False) -> Entry | None:
        try:
            raw = p.read_bytes()
        except FileNotFoundError:
            return None
        except OSError as e:
            print(f"warning: stage store entry {p} cannot be read ({e}); recomputing", file=sys.stderr)
            return None
        why = None
        try:
            doc = json.loads(raw)
            if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
                why = "not a stage entry"
            elif doc.get("key") != key or sha(doc.get("key_doc")) != key:
                why = "its key does not match its key document"
            elif not isinstance(doc.get("output"), dict) or sha(doc["output"]) != doc.get("output_sha256"):
                why = "its output does not match its sha256"
            elif traced and (
                not isinstance(doc.get("code"), dict) or not p.name.startswith(f"{key}.{sha(doc['code'])[:16]}.")
            ):
                why = "its code manifest does not match its file name"
        except ValueError as e:
            why = f"unreadable JSON: {e}"
        if why is not None:
            aside = p.with_name(f"{p.name}.corrupt-{os.getpid()}-{uuid.uuid4().hex[:6]}")
            with contextlib.suppress(OSError):
                os.rename(p, aside)
            print(f"warning: stage store entry {p} is corrupt ({why}); set aside, recomputing", file=sys.stderr)
            return None
        return Entry(
            key,
            str(doc.get("stage")),
            doc["output"],
            doc["output_sha256"],
            dict(doc.get("origin") or {}),
            doc.get("code") if traced else None,
            doc.get("key_doc"),
            str(doc.get("outcome") or OK),
        )

    def entries(self, stage: str):
        """Every verified entry of `stage`, in key order (a scan of the store: for what a caller reads across entries,
        such as the CPU time an excited-state screen measured per molecule)."""
        for p in sorted(self.root.glob("*/*.json")):
            key, _, code_sig = p.stem.partition(".")
            got = self._read(p, key, traced=bool(code_sig))
            if got is not None and got.stage == stage:
                yield got

    def all_entries(self):
        """Every verified entry in the store, of any stage, in path order: what `smeltery cache status|adopt` walk.
        Non-terminal entries are included, because the point of listing is to see them."""
        for p in sorted(self.root.glob("*/*.json")):
            key, _, code_sig = p.stem.partition(".")
            got = self._read(p, key, traced=bool(code_sig))
            if got is not None:
                yield got

    def put(
        self,
        key: str,
        key_doc: dict,
        stage: str,
        output: dict,
        origin: dict,
        code: dict | None = None,
        outcome: str = OK,
    ) -> bool:
        """Store one completed stage; False when an entry of `key` already exists (the first complete one wins).
        With `code` (a traced manifest), the entry is stored beside any made by other code. `outcome` names what
        kind of result it is: anything but `OK` is kept for the record and never served."""
        if sha(key_doc) != key:
            raise ValueError("a stage key must be the sha256 of its key document")
        doc = {
            "schema": SCHEMA,
            "key": key,
            "key_doc": key_doc,
            "stage": stage,
            "output": output,
            "output_sha256": sha(output),
            "origin": origin,
            "outcome": outcome,
        }
        if code is not None:
            doc["code"] = code
        final = self.path(key) if code is None else self.traced_path(key, code)
        final.parent.mkdir(parents=True, exist_ok=True)
        tmp = final.with_name(f".{final.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            with open(tmp, "wb") as fh:
                # key order kept (not sorted): a reused calc line is then byte-identical to the one first logged
                fh.write(json.dumps(doc, indent=1, allow_nan=True).encode() + b"\n")
                fh.flush()
                os.fsync(fh.fileno())
            try:
                os.link(tmp, final)
            except FileExistsError:
                # First writer wins -- unless what is there is not a measurement. A leg that did not converge used
                # to hold the key's one file, so the run that finally converged could never store its result.
                standing = self._read(final, key, traced=code is not None)
                if standing is None:
                    # `_read` set a corrupt entry aside, so the name is free again: one retry, then give up.
                    try:
                        os.link(tmp, final)
                        return True
                    except OSError:
                        return False
                if outcome != OK or standing.terminal:
                    return False
                os.replace(tmp, final)
            return True
        finally:
            with contextlib.suppress(OSError):
                tmp.unlink()


def adopt_items(store: StageStore, stage: str, settings, recompute, agrees, engine_names=(), task=None) -> dict:
    """Carry per-item entries keyed by the old whole-package identity (`identity`) over to traced keys, once one of
    them is shown to come out the same from the code on disk now. Never on trust:

    * Only entries of `stage` and exactly `settings` whose Python, numpy and ferric match this process's.
    * The cheapest of them (by its output's `cpu_s`) is recomputed: `recompute(entry)` runs it through
      `RunStages.measure_item`, so it is stored with this code's traced manifest. `agrees(old, new)` compares outputs.
    * Only if it agrees is every other entry stored under its traced key with that manifest, its origin naming the
      entry it was adopted from and the recomputation that verified it. The old entries are left in place.

    Returns what was done: `{"checked", "verified_by", "agrees", "adopted", "skipped"}`."""
    stages = RunStages(None, store)
    if not stages.enabled:
        raise RuntimeError(f"the stage store is not usable here: {stages.why_not}")
    want = sha(_plain(settings))
    base = {k: v for k, v in stages.base.items() if k != "rdkit"}
    legacy, skipped = [], []
    for e in store.entries(stage):
        doc = e.key_doc or {}
        if e.code is not None or doc.get("kind") != "measure" or sha(doc.get("settings")) != want:
            continue
        old = {k: v for k, v in (doc.get("identity") or {}).items() if k != "smeltery_source_sha256"}
        if old != base:
            skipped.append({"key": e.key, "why": "made under another Python, numpy or ferric"})
            continue
        if stages.has_item(stage, doc["upstream"], settings, engine_names, task):
            skipped.append({"key": e.key, "why": "already stored under its traced key"})
            continue
        legacy.append(e)
    report = {"checked": None, "verified_by": None, "agrees": None, "adopted": [], "skipped": skipped}
    if not legacy:
        return report
    probe = min(legacy, key=lambda e: float(e.output.get("cpu_s") or math.inf))
    fresh = recompute(probe)
    new_key = stages.item_key(stage, probe.key_doc["upstream"], settings, engine_names, task)
    hit = store.get_traced(new_key)
    report.update(checked=probe.key, verified_by=new_key, agrees=bool(hit is not None and agrees(probe.output, fresh)))
    if not report["agrees"]:
        return report
    for e in legacy:
        if e is probe:
            continue
        key, doc = stages._item_key(stage, e.key_doc["upstream"], settings, engine_names, task)
        origin = {**e.origin, "adopted": {"from": e.key, "verified_by": new_key, "checked": probe.key, "at": now()}}
        store.put(key, doc, stage, e.output, origin, hit.code)
        report["adopted"].append({"from": e.key, "to": key})
    return report


def _declarations_for(stage: str, kind: str) -> tuple[tuple[str, ...], str | None]:
    """The engines and task of a stored stage, read from the code that stage names: a tier by its registered name,
    an analysis by its method's hook. An unknown name declares nothing, so its entry keys exactly as before."""
    if kind == "rank":
        return (), "rank"
    from .tier_registry import registered_tiers

    cls = registered_tiers().get(stage)
    if cls is not None:
        try:
            obj = cls()
        except Exception:  # needs constructor inputs: its class attributes are what can be read
            obj = cls
        return declared_engines(obj), declared_task(obj)
    from .methods import registry

    spec = registry().get(stage)
    hook = None if spec is None else spec.hook
    if hook is None:
        return (), None
    return declared_engines(hook), declared_task(hook) or ("analysis" if kind == "analysis" else None)


def _adopted_doc(doc: dict, base: dict) -> tuple[str, dict] | None:
    """(key, key document) this stored entry would have under traced keys, or None when it cannot be carried over.

    Two shapes are carried: a whole stage (`stage`/`kind`/`upstream`/`settings`) and one SCF leg (`molecule`/
    `method`, `smeltery.scf_reuse`). Both had smeltery's whole source hashed into them through `identity`; both
    now carry `code: TRACED` instead, with the engines the stage declares and the task it asks them for."""
    if "molecule" in doc and isinstance(doc.get("method"), dict):
        engine_names, task = _declarations_for(str(doc["method"].get("tier")), "measure")
        new = {**doc, "engines": engines.key_identities(engine_names), "task": task, "identity": base, "code": TRACED}
        return sha(new), new
    if not all(k in doc for k in ("stage", "kind", "upstream", "settings")):
        return None
    engine_names, task = _declarations_for(str(doc["stage"]), str(doc["kind"]))
    new = {
        "stage": doc["stage"],
        "kind": doc["kind"],
        "upstream": doc["upstream"],
        "settings": doc["settings"],
        "identity": base,
        "engines": engines.key_identities(engine_names),
        "task": task,
        "code": TRACED,
    }
    return sha(new), new


def adopt_stages(store: StageStore, dry_run: bool = False) -> dict:
    """Carry a store built under the whole-package key over to traced keys, so an upgrade costs no entry.

    Sound with no recomputation, and only this far: an entry is adopted when its stored `identity` is EXACTLY this
    process's, `smeltery_source_sha256` included, which says the package on disk now is the package that computed it.
    It is then stored under its new key with the whole-package manifest as its code -- reusable while nothing in
    smeltery changes, which is precisely as strong as the entry it came from, and no stronger. Nothing here pretends
    to know which files an untraced entry read; new entries are traced, so a store narrows as it is used.

    So the one thing this cannot do is adopt a store after smeltery has already changed: there is no way to learn
    what the old bytes were, and inventing a manifest would serve a stale result. Such entries are reported as
    skipped with that reason, and recomputed as they always were.

    Returns `{"adopted", "skipped", "already", "legs", "stages"}` with a reason beside each skipped key.
    """
    ident, base = identity(), base_identity()
    whole = code_trace.whole_package()
    report: dict = {"adopted": [], "skipped": [], "already": 0, "legs": 0, "stages": 0}
    for root in (store, StageStore(store.root / "scf")):
        if not root.root.is_dir():
            continue
        for e in root.all_entries():
            doc = e.key_doc or {}
            if e.code is not None:
                report["already"] += 1
                continue
            if doc.get("identity") != ident:
                report["skipped"].append({"key": e.key, "why": "made by other code: what it read cannot be known"})
                continue
            made = _adopted_doc(doc, base)
            if made is None:
                report["skipped"].append({"key": e.key, "why": "its key document is not a stage or a leg"})
                continue
            new_key, new_doc = made
            if root.get_traced(new_key, whole) is not None:
                report["already"] += 1
                continue
            report["legs" if "molecule" in doc else "stages"] += 1
            if not dry_run:
                origin = {**e.origin, "adopted": {"from": e.key, "at": now(), "code": WHOLE_PACKAGE}}
                root.put(new_key, new_doc, e.stage, e.output, origin, whole, e.outcome)
            report["adopted"].append({"from": e.key, "to": new_key, "stage": e.stage})
    return report


def store_for(flag: str | os.PathLike[str] | None, env=None) -> StageStore | None:
    """`--stage-cache DIR`, else $SMELTERY_STAGE_CACHE, else no store."""
    env = os.environ if env is None else env
    where = flag if flag is not None else (env.get(ENV) or None)
    return None if where is None else StageStore(where)


def workspace_store(root: str | os.PathLike[str]) -> StageStore:
    return StageStore(Path(root) / STORE_DIR)


# ---- one run's stages ------------------------------------------------------------------------------------------


class Miss(Exception):
    """`lookup_only`: the stage is not stored, so nothing after it can be predicted either."""


def append_line(path: Path, row: dict) -> None:
    """One JSON line, appended in a single write and fsync'd: a kill leaves at most a torn last line."""
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        os.write(fd, (json.dumps(row, sort_keys=True, allow_nan=True) + "\n").encode())
        os.fsync(fd)
    finally:
        os.close(fd)


def read_progress(run_dir: str | os.PathLike[str]) -> list[dict] | None:
    """The completed stages a live (or interrupted) run logged; None when it left no stage log. A torn last line, from
    a kill mid-write, is dropped."""
    try:
        text = (Path(run_dir) / PROGRESS).read_text(encoding="utf-8")
    except OSError:
        return None
    rows = []
    for line in text.splitlines():
        with contextlib.suppress(ValueError):
            row = json.loads(line)
            if isinstance(row, dict) and "stage" in row:
                rows.append(row)
    return rows


def discard_progress(run_dir: str | os.PathLike[str]) -> None:
    with contextlib.suppress(FileNotFoundError):
        (Path(run_dir) / PROGRESS).unlink()


class RunStages:
    """One run's stages: digests them, reuses stored ones, stores completed ones, and logs each as it completes.

    `out_dir`: where OUT/stages.partial.jsonl goes (None: no log). `store`: the stage store (None: nothing reused or
    stored, and the record gets no `results.reuse`). `lookup_only`: predict, never run (`predict`).

    `recompute`: stage names to run even where the store holds them. This is how a cached number is verified: run
    the stage again and compare its output digest against the stored one. The store is still written to, and
    `put` keeps the first complete entry, so the entry under test survives the comparison rather than being
    replaced by it. A bypassed stage says so on its entry (`recomputed`), because a stage that was asked to run
    again and one the store simply did not hold are different facts about a run.
    """

    def __init__(
        self,
        out_dir=None,
        store: StageStore | None = None,
        *,
        lookup_only: bool = False,
        recompute: Iterable[str] = (),
    ) -> None:
        self.out_dir = None if out_dir is None else Path(out_dir)
        self.store = store
        #: Stages to run again rather than serve from the store; `measure` and `measure_item` consult it by name.
        self.recompute = frozenset(recompute)
        self.lookup_only = lookup_only
        self.identity = identity() if store is not None else None
        self.base = base_identity() if store is not None else None
        self.why_not = None if store is None else refusal(self.identity or {})
        self.enabled = store is not None and self.why_not is None
        self.entries: list[dict] = []
        self.plan_digest: str | None = None
        self._prev_output: str | None = None
        self.run_id: str | None = None
        #: The live set of smeltery files the measurement has run so far, while `measure` is tracing it. The per-SCF
        #: store reads it: everything that ran before a leg finished is a SUPERSET of what that leg depended on, and
        #: nothing that runs after it can have influenced it.
        self.traced_files: set[str] | None = None
        #: The last traced manifest this run stored, so a leg lookup is a stat rather than a bucket scan.
        self.code_sig: dict | None = None
        #: `{engine: identity}` of every engine any stage of this run declared: the run record's `engines`.
        self.engines: dict[str, dict] = {}
        if self.out_dir is not None and not lookup_only:
            discard_progress(self.out_dir)  # a rerun into OUT logs its own stages from the start

    def _done(self, entry: dict) -> None:
        self.entries.append(entry)
        if self.out_dir is not None and not self.lookup_only:
            self.out_dir.mkdir(parents=True, exist_ok=True)
            append_line(self.out_dir / PROGRESS, entry)
            liveness.beat(self.out_dir)  # a completed stage is progress (a campaign job's heartbeat; else nothing)

    def _engines_doc(self, engine_names) -> dict:
        """`{engine: what names its build}` for the key, and the same engines (in full) kept for the record."""
        names = tuple(engine_names or ())
        if names:
            for name, ident in engines.identities(names).items():
                self.engines.setdefault(name, ident)
        return engines.key_identities(names)

    def _key(self, stage, kind, upstream, settings, engine_names=(), task=None) -> tuple[str, dict]:
        """(the key, the document it is the sha256 of) of one whole stage: the block's identity.

        Smeltery's own code is NOT hashed in. The key carries `code: TRACED` and the entry keeps the sha256 of the
        files that actually ran (`smeltery.code_trace`), so an edit to a CLI flag or a Bench view no longer empties
        the store. What is in the key is the block: the engines it declares with their builds, the task it asks them
        for, its settings, and what it reads."""
        doc = {"stage": stage, "kind": kind, "upstream": upstream, "settings": _plain(settings)}
        doc["identity"] = self.base
        doc["engines"] = self._engines_doc(engine_names)
        doc["task"] = task
        doc["code"] = TRACED
        return sha(doc), doc

    def _whole_package_key(self, stage: str, kind: str, upstream: str, settings) -> tuple[str, dict]:
        """The key this stage had while smeltery's whole source was hashed into it. Looked up on a miss, so a store
        built before traced stage keys keeps answering (`_adopt`)."""
        doc = {"stage": stage, "kind": kind, "upstream": upstream, "settings": _plain(settings)}
        doc["identity"] = self.identity
        return sha(doc), doc

    def stage_key(self, stage: str, kind: str, upstream: str, settings, engine_names=(), task=None) -> str:
        """The key a whole stage of this run's identity is stored under."""
        return self._key(stage, kind, upstream, settings, engine_names, task)[0]

    def _item_key(self, stage: str, upstream: str, settings, engine_names=(), task=None) -> tuple[str, dict]:
        doc = {"stage": stage, "kind": "measure", "upstream": upstream, "settings": _plain(settings)}
        doc["identity"] = self.base
        doc["engines"] = self._engines_doc(engine_names)
        doc["task"] = task
        doc["code"] = TRACED
        return sha(doc), doc

    def _item_key_without_engines(self, stage: str, upstream: str, settings) -> tuple[str, dict]:
        """The item key from before engines and the task were declared. Adopted on a miss: the entry already carries
        a traced manifest, so carrying it over costs nothing and loses nothing."""
        doc = {"stage": stage, "kind": "measure", "upstream": upstream, "settings": _plain(settings)}
        doc["identity"] = self.base
        doc["code"] = TRACED
        return sha(doc), doc

    def item_key(self, stage: str, upstream: str, settings, engine_names=(), task=None) -> str:
        """The key one item of a measurement is stored under (what `measure_item` looks up)."""
        return self._item_key(stage, upstream, settings, engine_names, task)[0]

    def has_item(self, stage: str, upstream: str, settings, engine_names=(), task=None) -> bool:
        """Whether `measure_item` would reuse a stored item (computed by the code on disk now)."""
        if not self.enabled or self.store is None:
            return False
        return self.store.get_traced(self.item_key(stage, upstream, settings, engine_names, task)) is not None

    def _origin(self) -> dict:
        return {"run_id": self.run_id, "run_dir": None if self.out_dir is None else str(self.out_dir), "at": now()}

    def _lookup(self, key: str, doc: dict, old: tuple[str, dict] | None = None) -> Entry | None:
        """The stored entry of `key`, or one adopted from the key this stage had before (`_adopt`), or None."""
        if not self.enabled or self.store is None:
            return None
        hit = self.store.get_traced(key, self.code_sig)
        if hit is not None or old is None:
            return hit
        return self._adopt(key, doc, old)

    def _adopt(self, key: str, doc: dict, old: tuple[str, dict]) -> Entry | None:
        """Carry an entry stored under this stage's earlier key over to `key`, with no recomputation.

        Sound without one: the earlier key was derived from THIS process's identity, so an entry found under it was
        computed by the package that is on disk now, with this Python, numpy and ferric. What it is stored with
        decides how long it lasts:

        * an entry that already carries a traced manifest (an item key that only lacked the engines and the task)
          keeps that manifest, so it survives an unrelated edit exactly as a new entry would;
        * an entry from the whole-package key has no manifest, and nothing can say which files it read, so it is
          adopted under the whole-package manifest: reusable while nothing in smeltery changes, which is exactly as
          strong as the entry it came from. New entries of that stage are traced, so a store converges as it is used.
        """
        assert self.store is not None
        old_key, old_doc = old
        hit = self.store.get_traced(old_key) if (old_doc.get("code") == TRACED) else self.store.get(old_key)
        if hit is None:
            return None
        code = hit.code or code_trace.whole_package()
        origin = {
            **hit.origin,
            "adopted": {"from": old_key, "at": now(), "code": "traced" if hit.code else WHOLE_PACKAGE},
        }
        try:
            self.store.put(key, doc, hit.stage, hit.output, origin, code, hit.outcome)
        except OSError as e:
            print(f"warning: stage {hit.stage} not adopted into its new key: {e}", file=sys.stderr)
        return dataclasses.replace(hit, key=key, code=code, key_doc=doc, origin=origin)

    def _reused(self, entry: dict, hit: Entry) -> dict:
        entry.update(
            output_digest=hit.output_digest,
            output_digest_timeless=sha(_timeless(hit.output)),
            reused=True,
            reused_from={"digest": hit.key, **hit.origin},
        )
        print(
            f"reused stage {entry['stage']} from run {hit.origin.get('run_id')} ({hit.origin.get('run_dir')}), "
            f"stage digest {hit.key[:12]}: nothing recomputed"
        )
        return entry

    def _store(self, key, doc, stage, output, code=None, outcome: str = OK) -> str | None:
        """Store this stage for a later run, and say what became of it: `"written"`, `"already_present"` (another
        run got there first, and the first complete entry wins), or `"failed: ..."`.

        None where there is no store to write to. The answer goes on the stage's own entry, because "stored for
        later" is a thing the record should be able to say: a failed write went to stderr and nowhere else, so a
        run whose store silently took nothing looked exactly like one whose store took everything."""
        if not (self.enabled and self.store is not None):
            return None
        if code is not None:
            self.code_sig = code
        try:
            wrote = self.store.put(key, doc, stage, output, self._origin(), code, outcome)
        except OSError as e:  # a full disk must not cost the run its record: it only loses the reuse
            print(f"warning: stage {stage} not stored for reuse: {e}", file=sys.stderr)
            return f"failed: {e}"
        return "written" if wrote else "already_present"

    # -- before the measurement

    def plan_built(self, plan, rows: list[dict]) -> None:
        """The stages build_plan ran, completed: digest their output once (the measurement's upstream)."""
        self.plan_digest = plan_digest(plan)
        for r in rows:
            self._done(
                {
                    "stage": str(r["stage"]),
                    "kind": r.get("kind"),
                    "cacheable": False,
                    "recomputed": False,  # rebuilt every run in any case, so there is nothing to bypass
                    "why": WHY_PLAN,
                    "output_digest": self.plan_digest,
                    "reused": False,
                    "reused_from": None,
                }
            )

    # -- the measurement

    def measure(self, plan, run) -> None:
        """Reuse the stored measurement, or `run()` it (the tier, with its checkpoint) and store it."""
        tier = plan.tier
        upstream = self.plan_digest or plan_digest(plan)
        settings = tier.settings()
        engine_names, task = declared_engines(tier), declared_task(tier)
        key, doc = self._key(tier.name, "measure", upstream, settings, engine_names, task)
        cacheable = tier.name in CACHEABLE_TIERS and type(tier).__module__ == "smeltery.tiers"
        why = None if cacheable else "recomputed every run: a measurement hook may change more than it reports"
        if cacheable and (engine_why := engines.refusal(engine_names)):
            cacheable, why = False, engine_why
        # Asked to run again: the stage stays cacheable, because it is; this run simply declines to read it.
        recomputed = tier.name in self.recompute
        if recomputed and cacheable:
            why = "recomputed on purpose: this run was asked to run this stage rather than serve it"
        entry = {
            "stage": tier.name,
            "kind": "measure",
            "recomputed": recomputed,
            "cacheable": cacheable,
            "why": why,
            "digest": key,
            "upstream": upstream,
            "engines": list(engine_names),
            "task": task,
            "outcome": OK,  # what kind of result this is; a reused entry is terminal by construction
            "reused": False,
            "reused_from": None,
        }
        old_key = self._whole_package_key(tier.name, "measure", upstream, settings)
        hit = self._lookup(key, doc, old_key) if cacheable and not recomputed else None
        if hit is not None:
            for c in plan.candidates:
                for q, values in (hit.output.get("per_pose") or {}).get(c.name, {}).items():
                    c.per_pose[q] = list(values)
            tier.calc_log = [dict(r) for r in hit.output.get("calc_log") or []]
            if hasattr(tier, "failures"):  # failed SCFs of a reused measurement are still failed SCFs
                tier.failures = [dict(r) for r in hit.output.get("scf_failures") or []]
            self._prev_output = hit.output_digest
            self._done(self._reused(entry, hit))
            return
        if self.lookup_only:
            raise Miss(tier.name)
        before = {c.name: _plain(c.per_pose) for c in plan.candidates}
        with code_trace.trace() as ran:
            self.traced_files = ran  # the per-SCF store reads it while the legs run
            try:
                run()
            finally:
                self.traced_files = None
        output = {
            "per_pose": {
                c.name: {q: _plain(v) for q, v in c.per_pose.items() if before[c.name].get(q) != _plain(v)}
                for c in plan.candidates
            },
            "calc_log": _plain(list(getattr(tier, "calc_log", None) or [])),
        }
        if getattr(tier, "failures", None):  # only when there are some, so ordinary stage digests keep their value
            output["scf_failures"] = _plain(list(tier.failures))
        entry["output_digest"] = self._prev_output = sha(output)
        entry["output_digest_timeless"] = sha(_timeless(output))
        outcome = OK if not output.get("scf_failures") else "not_converged"
        entry["outcome"] = outcome
        if cacheable and sha(tier.settings()) == sha(settings):  # settings that changed while running: not reusable
            entry["published"] = self._store(key, doc, tier.name, output, code_trace.manifest_or_whole(ran), outcome)
        elif cacheable:
            entry.update(cacheable=False, why="the tier's recorded settings changed while it ran")
        self._done(entry)

    # -- a measurement made one item at a time

    def measure_item(self, stage, item, upstream, settings, run, engine_names=(), task=None) -> dict:
        """One item of a measurement that is computed item by item (an excited-state run's molecules): the stored
        output of an identical earlier item, or `run()`'s, stored as soon as it returns. So a run that fails on
        one item reuses every item finished before it, in this run or any other with the same store. `upstream`
        is everything the item's output depends on besides `settings` and the code identity (for a molecule, its
        canonical SMILES and whatever else its record reads); `run()` returns plain JSON.

        The code identity of an item is what ran: `run()` is traced (`smeltery.code_trace`), the entry keeps the
        sha256 of every smeltery source file that ran (and the modules those import directly), and a stored item is
        reused only while those files are unchanged. An edit to code the item never ran leaves it reusable. Python,
        numpy, RDKit and ferric's build are in the key (`base_identity`), and so are the engines the item declares
        with their builds, and the task it asks them for."""
        engine_names, task = tuple(engine_names or ()), task
        key, doc = self._item_key(stage, upstream, settings, engine_names, task)
        cacheable = True
        why = None
        if engine_why := engines.refusal(engine_names):
            cacheable, why = False, engine_why
        entry = {
            "stage": stage,
            "item": item,
            "kind": "measure",
            "cacheable": cacheable,
            "recomputed": stage in self.recompute,
            "why": why,
            "digest": key,
            "upstream": upstream,
            "engines": list(engine_names),
            "task": task,
            "reused": False,
            "reused_from": None,
        }
        old_key = self._item_key_without_engines(stage, upstream, settings) if engine_names or task else None
        hit = self._lookup(key, doc, old_key) if cacheable and stage not in self.recompute else None
        if hit is not None:
            self._done(self._reused(entry, hit))
            return json.loads(json.dumps(hit.output, allow_nan=True))
        if self.lookup_only:
            raise Miss(stage)
        with code_trace.trace() as ran:
            output = json.loads(json.dumps(run(), allow_nan=True))
        entry["output_digest"] = sha(output)
        entry["output_digest_timeless"] = sha(_timeless(output))
        if cacheable:
            entry["published"] = self._store(key, doc, stage, output, code_trace.manifest_or_whole(ran))
        self._done(entry)
        return output

    # -- the cut

    def cut(self, plan, results: dict) -> None:
        settings = {"keep": plan.cfg["cut"]["keep"], "z": plan.cfg["cut"].get("z", 2.0), "floor": plan.floor}
        upstream = self._prev_output or ""
        key, _doc = self._key("cut", "rank", upstream, settings, (), "rank")
        out = {k: _plain(results.get(k)) for k in ("paired_ddE", "unpaired_sem", "cut")}
        self._prev_output = sha(out)
        self._done(
            {
                "stage": "cut",
                "kind": "rank",
                "cacheable": False,
                "recomputed": False,
                "why": WHY_CUT,
                "engines": [],
                "task": "rank",
                "digest": key,
                "upstream": upstream,
                "output_digest": self._prev_output,
                "reused": False,
                "reused_from": None,
            }
        )

    # -- the analyses

    def analysis(self, spec, plan, rec, run) -> dict:
        """The analysis's dict: the stored one, or `run()`'s (stored when it can be)."""
        upstream = visible_digest(rec)
        settings = {"key": spec.key, "section": _plain(plan.cfg.get(spec.section))}
        engine_names = declared_engines(spec.hook)
        task = declared_task(spec.hook) or "analysis"
        key, doc = self._key(spec.key, "analysis", upstream, settings, engine_names, task)
        cacheable = not hasattr(spec.hook, "extra_fields")
        why = (
            None
            if cacheable
            else "recomputed every run: it builds its fields with an external program whose build smeltery cannot "
            "verify"
        )
        if cacheable and (engine_why := engines.refusal(engine_names)):
            cacheable, why = False, engine_why
        recomputed = spec.key in self.recompute
        if recomputed and cacheable:
            why = "recomputed on purpose: this run was asked to run this stage rather than serve it"
        entry = {
            "stage": spec.key,
            "kind": "analysis",
            "cacheable": cacheable,
            "recomputed": recomputed,
            "why": why,
            "digest": key,
            "upstream": upstream,
            "engines": list(engine_names),
            "task": task,
            "reused": False,
            "reused_from": None,
        }
        old_key = self._whole_package_key(spec.key, "analysis", upstream, settings)
        hit = self._lookup(key, doc, old_key) if cacheable else None
        if hit is not None:
            self._prev_output = hit.output_digest
            self._done(self._reused(entry, hit))
            return json.loads(json.dumps(hit.output["result"], allow_nan=True))
        if self.lookup_only:
            raise Miss(spec.key)
        with code_trace.trace() as ran:
            got = run()
        try:
            if not isinstance(got, dict):
                raise TypeError("not a dict")
            output = {"result": json.loads(json.dumps(got, allow_nan=True))}
        except (TypeError, ValueError):
            output, cacheable = None, False
            entry.update(cacheable=False, why="its result is not plain JSON, so it cannot be stored")
        entry["output_digest"] = self._prev_output = sha(output if output is not None else repr(got))
        if cacheable and output is not None:
            entry["published"] = self._store(key, doc, spec.key, output, code_trace.manifest_or_whole(ran))
        self._done(entry)
        return got

    # -- the record

    def counts(self) -> tuple[int, int]:
        """(stages reused, stages that could have been)."""
        cacheable = [e for e in self.entries if e.get("cacheable")]
        return sum(1 for e in cacheable if e.get("reused")), len(cacheable)

    def summary(self) -> dict | None:
        """`results.reuse`; None without a store (the record then keeps its old shape)."""
        if self.store is None:
            return None
        n, m = self.counts()
        return {
            "schema": REUSE_SCHEMA,
            "enabled": self.enabled,
            "why_not": self.why_not,
            "identity": self.identity,
            "engines": dict(self.engines),
            "plan_digest": self.plan_digest,
            "reused": n,
            "reusable": m,
            "stages": [dict(e) for e in self.entries],
        }


def predict(plan, store: StageStore | None) -> tuple[int, int, str | None]:
    """(stages an identical earlier run already stored, stages that can be reused, why reuse is off or None), found
    by walking the run's stages against the store without computing any: the chain stops at the first miss. `plan` is
    used up (its candidates take the stored values)."""
    from .methods import active_hooks
    from .planning import run_plan

    stages = RunStages(None, store, lookup_only=True)
    cacheable = int(plan.tier.name in CACHEABLE_TIERS) + sum(
        1 for s in active_hooks("analysis", plan.cfg) if not hasattr(s.hook, "extra_fields")
    )
    if store is None or not stages.enabled:
        return 0, cacheable, stages.why_not or ("no stage store" if store is None else None)
    with open(os.devnull, "w") as quiet, contextlib.redirect_stdout(quiet):
        try:
            run_plan(plan, stages=stages)
        except Miss:
            pass
    return stages.counts()[0], cacheable, None


def run_stages(run_dir: str | os.PathLike[str]) -> list[dict] | None:
    """A run's stages as it recorded them: `results.reuse.stages` of its run record once it is written (None when the
    run had no stage store), else the stage log of a live or stopped run (None when it left none)."""
    run_dir = Path(run_dir)
    found = sorted(run_dir.glob("run-*.json"))
    if found:
        try:
            reuse = (json.loads(found[0].read_text(encoding="utf-8")).get("results") or {}).get("reuse")
        except (OSError, ValueError):
            return None
        return list(reuse["stages"]) if isinstance(reuse, dict) and isinstance(reuse.get("stages"), list) else None
    return read_progress(run_dir)


def stage_lines(run_dir: str | os.PathLike[str]) -> list[str]:
    """`smeltery status`'s lines about stages: which completed (and which of those were reused), and the count."""
    rows = run_stages(run_dir)
    if not rows:
        return []
    names = ", ".join(f"{r['stage']}{' (reused)' if r.get('reused') else ''}" for r in rows)
    cacheable = [r for r in rows if r.get("cacheable")]
    n = sum(1 for r in cacheable if r.get("reused"))
    return [f"stages completed: {names}", f"stages reused: {n} of {len(cacheable)} reusable"]
