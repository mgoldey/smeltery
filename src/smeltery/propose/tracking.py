"""Training / evaluation tracking for surrogates: an attestation core record per run, mirrored to MLflow.

A surrogate fit, cross-validation or replay is a RUN, and smeltery records a run the way it records every other one: an
`attestation.run/1` core record in its own run directory (`core_record`), not a bespoke format.

    <root>/<run_id>/
        attestation/history.jsonl   learning / replay curves (`attestation.history/1`), finalized first
        attestation/digests.json    manifest of the run directory's files
        attestation/run.json        the core record, written last and never rewritten

Mapping onto the core record:

    family     `<kind>:<data sha256 [:12]>`: runs on the SAME labelled data, the only ones whose metrics compare
    arm        the surrogate / proposer's name (what is being compared within the family)
    config     the surrogate's configuration and the evaluation's parameters
    data       the labelled points' content digest (role `input`) and the manifest
    metrics    final scalars with their direction (nll: min, spearman: max, ...)
    history    the curves: per-iteration mean regret and best-so-far of a replay
    seeds      every seed the evaluation used
    code       smeltery's own identity, on the dependency ladder (`core_record._code`)
    ext        `smeltery.surrogate`: the subject's identity, the data's size and parent, the MLflow run

MLflow is the live view: parameters, metrics (curves as stepped metrics) and tags, for dashboards while a run is going.
It is optional (`pip install 'smeltery[tracking]'`) and is NOT the record: the attestation record is. The two are tied
both ways, in an order that never rewrites a finished record: the MLflow run is started first, its id goes into the
record's `ext`, and after the record is written the run is tagged with the record's sha256 and run directory. A run
that raises is marked FAILED in MLflow and leaves no core record (a record is a finished run).
"""

from __future__ import annotations

import hashlib
import math
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .. import core_record as _core
from ..al import Proposer, ScoredCandidate
from ..record import package_identity, smeltery_identity, strip_credentials
from .base import Surrogate
from .runrecord import _clean, data_digest, identity

SCHEMA_EXT = "smeltery.surrogate"
EXPERIMENT = "smeltery-surrogates"
#: Which way is better for each reported scalar; anything absent is reported with no direction.
DIRECTIONS = {
    "rmse": "min",
    "mae": "min",
    "nll": "min",
    "spearman": "max",
    "final_mean_regret": "min",
    "mean_iterations_to_best": "min",
    "n_reached_best": "max",
    "final_train_loss": "min",
    "final_val_loss": "min",
}
MLFLOW_PARAM_LIMIT = 500


class TrackingError(Exception):
    """Tracking could not be set up (a missing optional dependency) or a run could not be recorded."""


@dataclass(frozen=True)
class TrackedRun:
    """Where a tracked run went: the run directory, its core record, that record's sha256, and the MLflow run id."""

    run_dir: Path
    run_json: Path
    record_sha256: str
    mlflow_run_id: str | None


def _now() -> str:
    return _core._schema.format_timestamp(datetime.now(UTC))


def _require() -> None:
    if not _core.AVAILABLE:
        raise TrackingError(_core.NOT_INSTALLED)


# ---- MLflow ------------------------------------------------------------------------------------------------------


class MlflowSink:
    """The MLflow side of a tracked run, through `MlflowClient` (no global active run, so two sinks never collide).

    `tracking_uri` defaults to MLflow's own resolution (`MLFLOW_TRACKING_URI`, else `./mlruns`)."""

    def __init__(self, tracking_uri: str | None = None, experiment: str = EXPERIMENT):
        try:
            import mlflow
        except ImportError as e:  # pragma: no cover - exercised only without the extra
            raise TrackingError("mlflow is not installed (the `tracking` extra)") from e
        self._mlflow = mlflow
        self.tracking_uri = tracking_uri or mlflow.get_tracking_uri()
        self.client = mlflow.MlflowClient(tracking_uri=self.tracking_uri)
        found = self.client.get_experiment_by_name(experiment)
        self.experiment_id = found.experiment_id if found else self.client.create_experiment(experiment)
        self.experiment = experiment
        self.run_id: str | None = None

    @property
    def uri(self) -> str:
        """The tracking URI with any credentials removed: this goes into a record."""
        return strip_credentials(self.tracking_uri)

    def start(self, name: str, params: dict, tags: dict) -> str:
        run = self.client.create_run(self.experiment_id, run_name=name, tags={k: str(v) for k, v in tags.items()})
        self.run_id = run.info.run_id
        for key, value in _flatten(params).items():
            self.client.log_param(self.run_id, key, value[:MLFLOW_PARAM_LIMIT])
        return self.run_id

    def log(self, metrics: dict[str, float], curves: dict[str, Sequence[float]]) -> None:
        for name, value in metrics.items():
            if math.isfinite(value):  # MLflow has no NaN spelling worth keeping; the record holds it
                self.client.log_metric(self.run_id, name, float(value))
        for name, values in curves.items():
            for step, value in enumerate(values):
                if math.isfinite(value):
                    self.client.log_metric(self.run_id, name, float(value), step=step)

    def finish(self, tags: dict | None = None, *, failed: bool = False) -> None:
        for k, v in (tags or {}).items():
            self.client.set_tag(self.run_id, k, str(v))
        self.client.set_terminated(self.run_id, "FAILED" if failed else "FINISHED")


def _flatten(obj, prefix: str = "") -> dict[str, str]:
    """Nested config -> `a.b.c: "value"` (MLflow params are flat strings)."""
    if isinstance(obj, dict):
        out: dict[str, str] = {}
        for k, v in obj.items():
            out.update(_flatten(v, f"{prefix}.{k}" if prefix else str(k)))
        return out
    return {prefix or "value": str(obj)}


# ---- the attestation side ----------------------------------------------------------------------------------------


def _scalars(metrics: dict) -> dict[str, float]:
    """The numeric, non-curve entries of a metrics dict (a list is a curve, not a final value)."""
    return {k: float(v) for k, v in metrics.items() if isinstance(v, int | float) and not isinstance(v, bool)}


def _dependencies() -> list[dict]:
    mods = list(_core.CORE_PACKAGES) + [("mlflow-skinny", "mlflow")] * ("mlflow" in sys.modules)
    deps = [
        {
            **_core.dependency("python", None),
            "name": "python",
            "version": ".".join(map(str, sys.version_info[:3])),
            "provenance": "verified",
            "evidence": "sys.version_info of the interpreter that ran",
            "source": "system",
        }
    ]
    for dist, module in mods:
        deps.append(_core.dependency(dist, package_identity(dist, module)))
    return deps


def _fields(
    *,
    kind: str,
    run_id: str,
    arm: str,
    subject: dict,
    data: dict,
    parameters: dict,
    seeds: dict,
    scalars: dict[str, float],
    history_ref,
    manifest,
    started_at: str,
    finished_at: str,
    mlflow: dict | None,
) -> dict:
    ident = smeltery_identity()
    ext = {
        "kind": kind,
        "subject": subject,
        "data": data,
        "parameters": parameters,
        "mlflow": mlflow,
    }
    return {
        "schema": _core._schema.SCHEMA,
        "run_id": run_id,
        "family": f"{kind}:{data['data_sha256'][:12]}",
        "arm": arm,
        "status": "complete",
        "started_at": started_at,
        "finished_at": finished_at,
        "producer": _core.producer("smeltery surrogate"),
        "code": _core._code(ident, ident.get("version")),
        "config": {"subject": subject.get("config"), "parameters": parameters},
        "data": [
            {"name": "labels", "sha256": data["data_sha256"], "role": "input"},
            {"name": manifest.name, "sha256": manifest.sha256, "role": manifest.role},
        ],
        "metrics": [_core._metric(name, value, DIRECTIONS.get(name)) for name, value in sorted(scalars.items())],
        "history": None
        if history_ref is None
        else {
            "path": history_ref.path,
            "sha256": history_ref.sha256,
            "series": history_ref.series,
            "points": history_ref.points,
        },
        "seeds": {k: v for k, v in seeds.items()} or None,
        "dependencies": _dependencies(),
        "ext": {SCHEMA_EXT: _clean(ext)},
    }


def track_run(
    root: str | Path,
    *,
    kind: str,
    subject: dict,
    data: dict,
    parameters: dict,
    seeds: dict,
    compute: Callable[[], tuple[dict, dict[str, Sequence[float]]]],
    arm: str | None = None,
    run_id: str | None = None,
    sink: MlflowSink | None = None,
    artifacts: Callable[[Path], Sequence[Path]] | None = None,
) -> tuple[TrackedRun, dict]:
    """Run `compute() -> (metrics, curves)` as a tracked run under `<root>/<run_id>/`. Returns the `TrackedRun` and the
    metrics dict `compute` gave. `metrics` entries that are numbers are the record's final metrics; `curves` are
    `{name: [value per step]}` logged to the history sidecar (and to MLflow as stepped metrics).

    `artifacts(run_dir) -> [paths]` writes files (a checkpoint) into the run directory after `compute`: they are in the
    manifest the record binds by digest, and are logged to MLflow as artifacts.

    Order: MLflow run started (its id will be recorded) -> `compute` -> history finalized -> manifest -> core record ->
    MLflow tagged with the record's sha256. If `compute` raises, MLflow is marked FAILED and nothing is recorded."""
    _require()
    schema = _core._schema
    arm = arm or subject.get("ref") or subject["class"]
    started = _now()
    stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime())
    content = hashlib.sha256(
        str(_clean({"s": subject, "d": data, "p": parameters, "seeds": seeds})).encode()
    ).hexdigest()[:10]
    run_id = run_id or f"{kind}-{content}-{stamp}"
    run_dir = Path(root) / run_id
    mlflow_info = None
    if sink is not None:
        mid = sink.start(
            run_id,
            {"subject": subject.get("config"), **parameters, "kind": kind, "arm": arm},
            {"smeltery.kind": kind, "smeltery.arm": arm, "smeltery.data_sha256": data["data_sha256"]},
        )
        mlflow_info = {"run_id": mid, "experiment": sink.experiment, "tracking_uri": sink.uri}
    try:
        metrics, curves = compute()
        scalars = _scalars(metrics)
        if sink is not None:
            sink.log(scalars, curves)
        run_dir.mkdir(parents=True)
        files = list(artifacts(run_dir)) if artifacts is not None else []
        with schema.HistoryWriter(run_dir) as hist:
            for name, values in curves.items():
                series = hist.series(name)
                for step, value in enumerate(values):
                    hist.point(series, step, float(value), at=_now())
        manifest = _core._layout.write_manifest(run_dir)
        fields = _fields(
            kind=kind,
            run_id=run_id,
            arm=arm,
            subject=subject,
            data=data,
            parameters=parameters,
            seeds=seeds,
            scalars=scalars,
            history_ref=hist.ref,
            manifest=manifest,
            started_at=started,
            finished_at=_now(),
            mlflow=mlflow_info,
        )
        run_json = schema.write(schema.from_dict(fields), run_dir)
    except BaseException:
        if sink is not None:
            sink.finish(failed=True)
        raise
    digest = hashlib.sha256(run_json.read_bytes()).hexdigest()
    if sink is not None:
        for f in files:
            sink.client.log_artifact(sink.run_id, str(f))
        sink.finish({"attestation.run_sha256": digest, "attestation.run_dir": str(run_dir)})
    return TrackedRun(run_dir, run_json, digest, mlflow_info["run_id"] if mlflow_info else None), metrics


def _lineage(surrogate, eval_smiles: Sequence[str]) -> dict:
    """What a pretrained surrogate was pretrained on, and how many of the molecules it is being trained or judged on
    were in that set. A nonzero count means the evaluation is contaminated: the record says so, it does not hide it."""
    info = surrogate.lineage() if hasattr(surrogate, "lineage") else None
    if not info:
        return {}
    return {"pretrained_on": info, "pretrain_overlap_with_data": surrogate.pretrain_overlap(list(eval_smiles))}


# ---- evaluate and track ------------------------------------------------------------------------------------------


def track_cv(
    root: str | Path,
    history: Sequence[ScoredCandidate],
    make_surrogate: Callable[[], Surrogate],
    *,
    parent_smiles: str,
    k: int | None = 5,
    seed: int = 0,
    maximize: bool = False,
    extra_data: dict | None = None,
    sink: MlflowSink | None = None,
    arm: str | None = None,
    solvent: str | None = None,
) -> tuple[TrackedRun, dict]:
    """Cross-validate a surrogate (`evaluate.cross_validate`) as a tracked run. Returns `(run, metrics)`."""
    from .evaluate import cross_validate

    scored = [c for c in history if c.score is not None]

    def compute():
        res = cross_validate(
            history, make_surrogate, parent_smiles=parent_smiles, k=k, seed=seed, maximize=maximize, solvent=solvent
        )
        return res.metrics, {}

    return track_run(
        root,
        kind="cv",
        subject=identity(make_surrogate()),
        data={
            "data_sha256": data_digest(history),
            "n_points": len(scored),
            "parent_smiles": parent_smiles,
            "solvent": solvent,
            **_lineage(make_surrogate(), [c.smiles for c in scored]),
            **(extra_data or {}),
        },
        parameters={"k": k, "maximize": maximize, "include_label_noise": True},
        seeds={"folds": seed},
        compute=compute,
        arm=arm,
        sink=sink,
    )


def track_replay(
    root: str | Path,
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
    sink: MlflowSink | None = None,
) -> tuple[list[TrackedRun], dict]:
    """Run `evaluate.compare_replays` once, then track ONE run per proposer (arm = its name, family shared), each with
    its own summary scalars and its mean-regret / mean-best curves. Returns `(runs, compare_replays result)`."""
    from .evaluate import compare_replays

    res = compare_replays(
        labels, proposers, seeds=seeds, n_initial=n_initial, iterations=iterations, batch=batch, maximize=maximize
    )
    digest = data_digest(
        ScoredCandidate(smiles=s, name=s, score=v, uncertainty=u, n_poses=None, iteration=0)
        for s, (v, u) in labels.items()
    )
    data = {"data_sha256": digest, "n_points": len(labels), "parent_smiles": parent_smiles, **(extra_data or {})}
    params = {
        "n_initial": n_initial,
        "iterations": iterations,
        "batch": batch,
        "maximize": maximize,
        "paired_initial_batches": True,
    }
    runs = []
    for name, factory in proposers.items():
        summary = res["summary"][name]

        def compute(summary=summary):
            curves = {k: summary[k] for k in ("mean_regret_curve", "mean_best_curve")}
            return {k: v for k, v in summary.items() if k not in curves and v is not None}, curves

        run, _ = track_run(
            root,
            kind="replay",
            subject=identity(factory(int(seeds[0])), ref=name),
            data=data,
            parameters=params,
            seeds={"replays": [int(s) for s in seeds]},
            compute=compute,
            arm=name,
            sink=sink,
        )
        runs.append(run)
    return runs, res


# ---- reading -----------------------------------------------------------------------------------------------------


def read_runs(root: str | Path, *, family: str | None = None) -> list[dict]:
    """Every tracked run under `root` as `{run_id, family, arm, metrics: {name: value}, mlflow_run_id, run_dir}`,
    read through the schema reader (so a malformed record raises). `family` restricts to one family."""
    _require()
    out = []
    for run_json in sorted(Path(root).glob("*/attestation/run.json")):
        rec = _core._schema.read(run_json.parent.parent)
        if SCHEMA_EXT not in rec.ext or (family is not None and rec.family != family):
            continue
        out.append(
            {
                "run_id": rec.run_id,
                "family": rec.family,
                "arm": rec.arm,
                "metrics": {m.name: m.value for m in rec.metrics},
                "mlflow_run_id": ((rec.ext[SCHEMA_EXT].get("mlflow")) or {}).get("run_id"),
                "run_dir": str(run_json.parent.parent),
            }
        )
    return out


def leaderboard(runs: Sequence[dict], metric: str, *, lower_is_better: bool = True) -> list[dict]:
    """Runs ranked by `metric`, which must be compared only within one family (same data); runs lacking it, or with a
    non-finite value, are listed last rather than dropped."""

    def finite(r):
        v = r["metrics"].get(metric)
        return isinstance(v, int | float) and math.isfinite(v)

    have = sorted((r for r in runs if finite(r)), key=lambda r: r["metrics"][metric], reverse=not lower_is_better)
    return have + [r for r in runs if not finite(r)]


def track_fit(
    root: str | Path,
    history: Sequence[ScoredCandidate],
    make_surrogate: Callable[[], Surrogate],
    *,
    parent_smiles: str,
    extra_data: dict | None = None,
    sink: MlflowSink | None = None,
    arm: str | None = None,
    solvent: str | None = None,
) -> tuple[TrackedRun, Surrogate]:
    """Fit a surrogate on every scored point as a tracked TRAINING run. Its learning curves (`history_`: train and
    validation loss per epoch, for a surrogate that has them) go to the history sidecar and MLflow; a surrogate with
    `save(path)` has its checkpoint written into the run directory (`model.pt`), bound by the manifest's digest.
    Returns `(run, fitted surrogate)`."""
    from .features import featurize, stack

    scored = [c for c in history if c.score is not None and math.isfinite(float(c.score))]
    surrogate = make_surrogate()

    def compute():
        F, D = stack([featurize(c.smiles, parent_smiles, solvent=solvent) for c in scored])
        y = [float(c.score) for c in scored]
        sem = [c.uncertainty if c.uncertainty is not None else float("nan") for c in scored]
        from .base import call_fit

        call_fit(surrogate, F, D, y, sem, [c.smiles for c in scored])
        curves = dict(getattr(surrogate, "history_", {}) or {})
        final = {f"final_{k}": v[-1] for k, v in curves.items() if v}
        return {"n_points": len(scored), "n_epochs": max((len(v) for v in curves.values()), default=0), **final}, curves

    def checkpoint(run_dir: Path):
        return [surrogate.save(run_dir / "model.pt")] if hasattr(surrogate, "save") else []

    run, _ = track_run(
        root,
        kind="fit",
        subject=identity(surrogate),
        data={
            "data_sha256": data_digest(history),
            "n_points": len(scored),
            "parent_smiles": parent_smiles,
            "solvent": solvent,
            **_lineage(surrogate, [c.smiles for c in scored]),
            **(extra_data or {}),
        },
        parameters={},
        seeds={"surrogate": int(getattr(surrogate, "seed", 0))},
        compute=compute,
        arm=arm,
        sink=sink,
        artifacts=checkpoint,
    )
    return run, surrogate


def track_pretrain(
    root: str | Path,
    labels,
    make_surrogate: Callable[[], Surrogate],
    *,
    parent_smiles: str,
    extra_data: dict | None = None,
    sink: MlflowSink | None = None,
    arm: str | None = None,
) -> tuple[TrackedRun, Surrogate]:
    """Pretrain a surrogate on a `labelsets.LabelSet` as a tracked run: the set's content digest is the run's data (so
    the fine-tuned model's `lineage` ties back to it), the pretraining loss curve goes to the history sidecar and
    MLflow,
    and the pretrained checkpoint (`pretrained.pt`, weights only; load it and `fit`) is written into the run directory.
    The surrogate must have `pretrain(smiles, y, sem, D, data_sha256=)`. Returns `(run, pretrained surrogate)`."""
    from .features import featurize, stack

    surrogate = make_surrogate()

    def compute():
        _, D = stack(
            [featurize(s, parent_smiles, solvent=sol) for s, sol in zip(labels.smiles, labels.solvent, strict=True)]
        )
        sem = [float("nan") if e is None else e for e in labels.sem]
        surrogate.pretrain(labels.smiles, labels.y, sem, D, data_sha256=labels.sha256)
        curves = dict(getattr(surrogate, "history_", {}) or {})
        return {
            "n_points": len(labels),
            "n_unparseable": labels.n_unparseable,
            "n_nonfinite": labels.n_nonfinite,
            "n_duplicates_merged": labels.n_duplicates_merged,
            **{f"final_{k}": v[-1] for k, v in curves.items() if v},
        }, curves

    def checkpoint(run_dir: Path):
        return [surrogate.save(run_dir / "pretrained.pt")]

    run, _ = track_run(
        root,
        kind="pretrain",
        subject=identity(surrogate),
        data={
            "data_sha256": labels.sha256,
            "solvents": sorted({s for s in labels.solvent if s is not None}),
            "n_points": len(labels),
            "parent_smiles": parent_smiles,
            **(extra_data or {}),
        },
        parameters={},
        seeds={"surrogate": int(getattr(surrogate, "seed", 0))},
        compute=compute,
        arm=arm,
        sink=sink,
        artifacts=checkpoint,
    )
    return run, surrogate
