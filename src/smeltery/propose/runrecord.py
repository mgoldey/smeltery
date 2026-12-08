"""A record of one surrogate evaluation, content-addressed, so a result can be found, compared and reproduced.

A cross-validation or a replay produces numbers; without a record they are a line in a terminal. A record states what
was evaluated and on what, so that two runs can be compared knowing they are comparable, and so a result six months
later can be tied to the exact data and code that produced it:

    schema        "smeltery.surrogate-run/1"
    kind          "cv" or "replay"
    subject       the surrogate or proposer: module, class, version, sha256 of its module source, and its config
    data          what it was evaluated on: the sha256 of the labelled points (`data_digest`), their count, the parent
    parameters    the evaluation's own settings (folds, batch size, iterations, objective sense)
    seeds         every seed the evaluation used
    metrics       the results (`evaluate.predictive_metrics` for a cv, the `compare_replays` summary for a replay)
    environment   python, numpy, rdkit and smeltery versions
    record_id     sha256 of the canonical bytes of everything above

There is no timestamp and no host name: the same evaluation of the same data by the same code gives the same bytes, so
`record_id` is a content address. Writing a record whose id already exists is a no-op (it is the same record);
`read_records` recomputes every id, so an edited file is reported, not trusted.

This is the surrogate-side counterpart of the dataset directory (`dataset_record`): that pins the DATA a model trains
on by content digest; this pins what was done with it. Pass the dataset's content digest as `data["dataset_sha256"]`
(`extra_data=`) to link the two.
"""

from __future__ import annotations

import dataclasses
import hashlib
import importlib.metadata
import json
import math
import os
import platform
import sys
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path

from ..al import Proposer, ScoredCandidate, _canonical_bytes
from .base import Surrogate

SCHEMA = "smeltery.surrogate-run/1"
#: A list longer than this in a config is summarised by its length and sha256, not stored.
LONG_LIST = 20
KINDS = ("cv", "replay")


class RunRecordError(Exception):
    """A record could not be written or does not verify."""


# ---- making a value JSON-safe, deterministically -------------------------------------------------------------------


def _clean(obj):
    """JSON-safe: NaN / inf become None (undefined, never the string "NaN"), numpy scalars and arrays become Python,
    tuples become lists, mapping keys become strings."""
    try:
        import numpy as np

        if isinstance(obj, np.generic):
            obj = obj.item()
        elif isinstance(obj, np.ndarray):
            obj = obj.tolist()
    except ImportError:  # pragma: no cover - numpy is a core dependency
        pass
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {str(k): _clean(v) for k, v in obj.items()}
    if isinstance(obj, list | tuple):
        return [_clean(v) for v in obj]
    if obj is None or isinstance(obj, bool | int | str):
        return obj
    return repr(obj)  # an object with no JSON form is recorded by its repr, never dropped


def config_of(obj) -> dict:
    """The configuration of a surrogate or proposer, from what it exposes: its public dataclass fields (recursively),
    else its public simple attributes. Fitted state (a leading underscore, a trailing underscore, arrays) is not
    configuration and is left out."""

    def conf(o):
        if dataclasses.is_dataclass(o) and not isinstance(o, type):
            return {
                f.name: conf(getattr(o, f.name))
                for f in dataclasses.fields(o)
                if not f.name.startswith("_") and not f.name.endswith("_")
            }
        if isinstance(o, dict):
            return {str(k): conf(v) for k, v in o.items()}
        if isinstance(o, list | tuple):
            if len(o) > LONG_LIST:  # a candidate pool is data, not configuration: record its size and digest
                blob = json.dumps(_clean(list(o)), separators=(",", ":")).encode()
                return {"n_items": len(o), "sha256": hashlib.sha256(blob).hexdigest()}
            return [conf(v) for v in o]
        return o

    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return _clean(conf(obj))
    simple = {
        k: v
        for k, v in vars(obj).items()
        if not k.startswith("_") and not k.endswith("_") and isinstance(v, int | float | str | bool | type(None))
    }
    return _clean(simple)


def identity(obj, ref: str | None = None) -> dict:
    """What is OBSERVABLE about a surrogate or proposer: its module, class, module version when it has one, the sha256
    of its module's source file, and its configuration. Never guessed (the same rule as `al.proposer_identity`)."""
    module = sys.modules.get(type(obj).__module__)
    source_sha256 = None
    path = getattr(module, "__file__", None)
    if path:
        try:
            source_sha256 = hashlib.sha256(Path(path).read_bytes()).hexdigest()
        except OSError:
            source_sha256 = None
    return {
        "ref": ref,
        "module": type(obj).__module__,
        "class": type(obj).__name__,
        "version": getattr(module, "__version__", None),
        "source_sha256": source_sha256,
        "config": config_of(obj),
    }


def data_digest(history: Iterable[ScoredCandidate]) -> str:
    """sha256 of the labelled points an evaluation used: `[smiles, score, uncertainty]`, scored points only, sorted by
    SMILES, so the order they were collected in does not change it. Anything that changes a value changes the digest."""
    rows = sorted(
        [c.smiles, c.score, c.uncertainty] for c in history if c.score is not None and math.isfinite(float(c.score))
    )
    return hashlib.sha256(json.dumps(_clean(rows), separators=(",", ":")).encode()).hexdigest()


def environment() -> dict:
    """Versions that can change a number: no clock, no host."""

    def ver(name: str) -> str | None:
        try:
            return importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            return None

    return {
        "python": platform.python_version(),
        "numpy": ver("numpy"),
        "rdkit": ver("rdkit"),
        "smeltery": ver("smeltery"),
        "ferric": ver("ferric"),
    }


# ---- records ---------------------------------------------------------------------------------------------------------


def _id_of(body: dict) -> str:
    return hashlib.sha256(_canonical_bytes(body)).hexdigest()


def make_record(
    kind: str,
    *,
    subject: dict,
    data: dict,
    parameters: dict,
    seeds: dict,
    metrics: dict,
    env: dict | None = None,
) -> dict:
    """A record with its `record_id`. Everything is cleaned to strict JSON first, so the id is of what is stored."""
    if kind not in KINDS:
        raise RunRecordError(f"kind must be one of {KINDS}, got {kind!r}")
    body = _clean(
        {
            "schema": SCHEMA,
            "kind": kind,
            "subject": subject,
            "data": data,
            "parameters": parameters,
            "seeds": seeds,
            "metrics": metrics,
            "environment": env if env is not None else environment(),
        }
    )
    return {**body, "record_id": _id_of(body)}


def verify(record: dict) -> bool:
    """True when `record_id` is the content address of the rest of the record."""
    body = {k: v for k, v in record.items() if k != "record_id"}
    return record.get("schema") == SCHEMA and record.get("record_id") == _id_of(body)


def write_record(directory: str | os.PathLike[str], record: dict) -> Path:
    """Write `<dir>/<first 16 hex of record_id>.json` atomically. The same record again is a no-op; a different record
    that lands on the same name is refused (a 64-bit prefix collision is a cause for alarm, not for overwriting)."""
    if not verify(record):
        raise RunRecordError("the record does not verify: its record_id is not the digest of its content")
    d = Path(directory)
    d.mkdir(parents=True, exist_ok=True)
    dest = d / f"{record['record_id'][:16]}.json"
    data = _canonical_bytes(record)
    if dest.exists():
        if json.loads(dest.read_bytes()).get("record_id") == record["record_id"]:
            return dest
        raise RunRecordError(f"{dest.name} exists and holds a different record")
    tmp = dest.with_suffix(".json.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, dest)
    return dest


def read_records(directory: str | os.PathLike[str], *, kind: str | None = None) -> list[dict]:
    """Every record in `directory` (sorted by id), each re-verified. A file that is not a record is skipped; one that
    claims to be a record but does not verify raises, so a hand-edited result cannot be read as a measured one."""
    out = []
    for path in sorted(Path(directory).glob("*.json")):
        try:
            rec = json.loads(path.read_bytes())
        except (OSError, ValueError):
            continue
        if not isinstance(rec, dict) or rec.get("schema") != SCHEMA:
            continue
        if not verify(rec):
            raise RunRecordError(f"{path.name} does not verify: it was edited after it was written")
        if kind is None or rec.get("kind") == kind:
            out.append(rec)
    return out


def _dig(rec: dict, path: str):
    cur = rec
    for part in path.split("."):
        cur = cur.get(part) if isinstance(cur, dict) else None
    return cur


def leaderboard(
    records: Sequence[dict], metric: str, *, kind: str | None = None, lower_is_better: bool = True
) -> list[dict]:
    """Records ranked by a dotted `metric` path (e.g. `metrics.nll`, or `metrics.final_mean_regret`). Records without
    a value for it are listed last, not dropped. Only records on the SAME data are comparable: group by
    `data.data_sha256` first (`group_by_data`) and rank within each."""
    rows = [r for r in records if kind is None or r["kind"] == kind]
    have = [r for r in rows if isinstance(_dig(r, metric), int | float)]
    lacking = [r for r in rows if r not in have]
    have.sort(key=lambda r: _dig(r, metric), reverse=not lower_is_better)
    return have + lacking


def group_by_data(records: Iterable[dict]) -> dict[str, list[dict]]:
    """Records grouped by the digest of the data they were evaluated on; only within a group is a ranking meaningful."""
    groups: dict[str, list[dict]] = {}
    for r in records:
        groups.setdefault(str(_dig(r, "data.data_sha256")), []).append(r)
    return groups


# ---- evaluate and record ---------------------------------------------------------------------------------------------


def record_cv(
    directory: str | os.PathLike[str],
    history: Sequence[ScoredCandidate],
    make_surrogate: Callable[[], Surrogate],
    *,
    parent_smiles: str,
    k: int | None = 5,
    seed: int = 0,
    maximize: bool = False,
    extra_data: dict | None = None,
) -> tuple[dict, Path]:
    """Cross-validate a surrogate (`evaluate.cross_validate`) and write the record. Returns `(record, path)`."""
    from .evaluate import cross_validate

    res = cross_validate(history, make_surrogate, parent_smiles=parent_smiles, k=k, seed=seed, maximize=maximize)
    scored = [c for c in history if c.score is not None]
    rec = make_record(
        "cv",
        subject=identity(make_surrogate()),
        data={
            "data_sha256": data_digest(history),
            "n_points": len(scored),
            "parent_smiles": parent_smiles,
            **(extra_data or {}),
        },
        parameters={"k": k, "maximize": maximize, "include_label_noise": True},
        seeds={"folds": seed},
        metrics=res.metrics,
    )
    return rec, write_record(directory, rec)


def record_replay(
    directory: str | os.PathLike[str],
    labels: dict[str, tuple[float, float | None]],
    proposers: dict[str, Callable[[int], Proposer]],
    *,
    parent_smiles: str,
    seeds: Sequence[int],
    n_initial: int,
    iterations: int,
    batch: int,
    maximize: bool = False,
    extra_data: dict | None = None,
) -> tuple[list[dict], list[Path]]:
    """Run `evaluate.compare_replays` and write ONE record per proposer, each carrying that proposer's summary and the
    shared data digest, so they group together under `group_by_data`. Returns `(records, paths)`."""
    from .evaluate import compare_replays

    res = compare_replays(
        labels,
        proposers,
        seeds=seeds,
        n_initial=n_initial,
        iterations=iterations,
        batch=batch,
        maximize=maximize,
    )
    digest = data_digest(
        ScoredCandidate(smiles=s, name=s, score=v, uncertainty=u, n_poses=None, iteration=0)
        for s, (v, u) in labels.items()
    )
    records, paths = [], []
    for name, factory in proposers.items():
        rec = make_record(
            "replay",
            subject={**identity(factory(int(seeds[0])), ref=name)},
            data={"data_sha256": digest, "n_points": len(labels), "parent_smiles": parent_smiles, **(extra_data or {})},
            parameters={
                "n_initial": n_initial,
                "iterations": iterations,
                "batch": batch,
                "maximize": maximize,
                "paired_initial_batches": True,
            },
            seeds={"replays": [int(s) for s in seeds]},
            metrics=res["summary"][name],
        )
        records.append(rec)
        paths.append(write_record(directory, rec))
    return records, paths
