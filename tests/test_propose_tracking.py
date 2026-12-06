"""Surrogate training/evaluation tracking: an attestation core record per run, mirrored to a local MLflow store."""

from __future__ import annotations

import hashlib
import json

import numpy as np
import pytest

pytest.importorskip("attestation_schema")
mlflow = pytest.importorskip("mlflow")

import attestation_schema as schema  # noqa: E402

from smeltery.al import PoolProposer, ScoredCandidate  # noqa: E402
from smeltery.propose import GaussianProcess, GPProposer  # noqa: E402
from smeltery.propose import tracking as tr  # noqa: E402

PARENT = "c1ccccc1C(=O)O"
SUBS = {"F": "F", "Cl": "Cl", "C": "C", "N": "N", "O": "O", "CN": "C#N"}


def _pool():
    p = GPProposer(parent_smiles=PARENT, substituents=SUBS, max_candidates=80)
    pool = p._ensure_pool()
    return [s for s in pool if s != pool[0]]


def _label(smi: str) -> float:
    return 100.0 + 20.0 * ("F" in smi) + 8.0 * ("C#N" in smi) - 5.0 * ("Cl" in smi) + 0.3 * len(smi)


def _history(n):
    return [
        ScoredCandidate(smiles=s, name=f"c{i}", score=_label(s), uncertainty=1.0, n_poses=3, iteration=0)
        for i, s in enumerate(_pool()[:n])
    ]


@pytest.fixture(autouse=True)
def _file_store(monkeypatch):
    # mlflow-skinny has no SQL backend and MLflow now refuses the file store unless asked; the tests use a local one.
    monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", "true")


@pytest.fixture
def sink(tmp_path):
    return tr.MlflowSink(f"file://{tmp_path / 'mlruns'}", experiment="t")


def test_a_cv_run_is_an_attestation_core_record_tied_to_its_data_and_mlflow_run(tmp_path, sink):
    hist = _history(12)
    run, metrics = tr.track_cv(
        tmp_path / "runs", hist, lambda: GaussianProcess(noise_floor=1.0), parent_smiles=PARENT, k=4, seed=2, sink=sink
    )
    rec = schema.read(run.run_dir)
    assert rec.family.startswith("cv:") and rec.arm == "GaussianProcess" and rec.status == "complete"
    assert {m.name for m in rec.metrics} >= {"nll", "mae", "coverage_95"}
    assert next(m for m in rec.metrics if m.name == "nll").direction == "min"
    assert rec.seeds == {"folds": 2}
    assert any(d.role == "input" and d.name == "labels" for d in rec.data)
    ext = rec.ext[tr.SCHEMA_EXT]
    assert ext["data"]["n_points"] == 12 and ext["subject"]["class"] == "GaussianProcess"
    assert ext["mlflow"]["run_id"] == run.mlflow_run_id
    # the record's own bytes are what MLflow was tagged with: finished records are never rewritten
    assert run.record_sha256 == hashlib.sha256(run.run_json.read_bytes()).hexdigest()
    ml = sink.client.get_run(run.mlflow_run_id)
    assert ml.data.tags["attestation.run_sha256"] == run.record_sha256
    assert ml.info.status == "FINISHED" and ml.data.metrics["nll"] == pytest.approx(metrics["nll"])
    assert ml.data.params["subject.noise_floor"] == "1.0"


def test_a_replay_logs_its_curves_to_the_history_sidecar_and_to_mlflow(tmp_path, sink):
    labels = {s: (_label(s), 1.0) for s in _pool()}
    facs = {
        "gp": lambda seed: GPProposer(parent_smiles=PARENT, candidates=list(labels), maximize=True, seed=seed),
        "random": lambda seed: PoolProposer(list(labels), seed=seed),
    }
    runs, res = tr.track_replay(
        tmp_path / "runs", labels, facs, parent_smiles=PARENT, seeds=[0, 1], n_initial=3, iterations=2, batch=2,
        maximize=True, sink=sink,
    )  # fmt: skip
    assert len(runs) == 2
    recs = [schema.read(r.run_dir) for r in runs]
    assert recs[0].family == recs[1].family and {r.arm for r in recs} == {"gp", "random"}
    curves = {s.name: s for s in schema.read_history(runs[0].run_dir)}
    assert [p.step for p in curves["mean_regret_curve"].points] == [0, 1, 2]
    assert recs[0].history is not None and recs[0].history.series == 2
    ml = sink.client.get_metric_history(runs[0].mlflow_run_id, "mean_regret_curve")
    assert [m.step for m in ml] == [0, 1, 2]
    rows = tr.read_runs(tmp_path / "runs", family=recs[0].family)
    best = tr.leaderboard(rows, "final_mean_regret")
    assert best[0]["metrics"]["final_mean_regret"] <= best[-1]["metrics"]["final_mean_regret"]
    assert res["summary"]["gp"]["n_seeds"] == 2


def test_tracking_without_mlflow_still_writes_the_record(tmp_path):
    run, _ = tr.track_cv(
        tmp_path, _history(10), lambda: GaussianProcess(noise_floor=1.0), parent_smiles=PARENT, k=3, seed=0
    )
    assert run.mlflow_run_id is None and schema.read(run.run_dir).ext[tr.SCHEMA_EXT]["mlflow"] is None


def test_a_failing_run_marks_mlflow_failed_and_leaves_no_core_record(tmp_path, sink):
    def boom():
        raise RuntimeError("diverged")

    with pytest.raises(RuntimeError):
        tr.track_run(
            tmp_path,
            kind="cv",
            subject={"class": "X", "config": {}},
            data={"data_sha256": "0" * 64, "n_points": 0},
            parameters={},
            seeds={},
            compute=boom,
            run_id="bad",
            sink=sink,
        )
    assert not list(tmp_path.glob("*/attestation/run.json"))
    assert sink.client.get_run(sink.run_id).info.status == "FAILED"


def test_the_mlflow_uri_in_a_record_never_carries_credentials(tmp_path):
    s = tr.MlflowSink(f"file://{tmp_path / 'm'}", experiment="t")
    s.tracking_uri = "https://user:secret@mlflow.example.org/x"
    assert "secret" not in s.uri and "user" not in s.uri


def test_nonfinite_metrics_are_recorded_but_not_sent_to_mlflow(tmp_path, sink):
    run, _ = tr.track_run(
        tmp_path,
        kind="cv",
        subject={"class": "X", "config": {}},
        data={"data_sha256": "1" * 64, "n_points": 3},
        parameters={},
        seeds={},
        compute=lambda: ({"nll": float("nan"), "mae": 2.0}, {}),
        sink=sink,
    )
    rec = schema.read(run.run_dir)
    nll = next(m for m in rec.metrics if m.name == "nll").value
    assert nll != nll  # NaN round-trips
    assert "nll" not in sink.client.get_run(run.mlflow_run_id).data.metrics
    json.loads(run.run_json.read_text())  # strict JSON


def test_a_neural_training_run_stores_curves_and_a_checkpoint_bound_by_the_manifest(tmp_path, sink):
    pytest.importorskip("torch")
    import numpy as np

    from smeltery.propose.neural import NeuralSurrogate

    hist = _history(14)
    make = lambda: NeuralSurrogate(hidden=16, ffn_hidden=16, n_members=2, epochs=12, warmup=2, batch_size=8)  # noqa: E731
    run, fitted = tr.track_fit(tmp_path / "runs", hist, make, parent_smiles=PARENT, sink=sink)
    rec = schema.read(run.run_dir)
    assert rec.family.startswith("fit:") and rec.history is not None
    curves = {s.name: s for s in schema.read_history(run.run_dir)}
    assert len(curves["train_loss"].points) == 12
    assert next(m for m in rec.metrics if m.name == "final_train_loss").direction == "min"
    manifest = json.loads((run.run_dir / "attestation" / "digests.json").read_text())
    assert "model.pt" in json.dumps(manifest)  # the checkpoint is bound by digest
    restored = NeuralSurrogate.load(run.run_dir / "model.pt")
    smi = [c.smiles for c in hist]
    from smeltery.propose.features import featurize, stack

    F, D = stack([featurize(s, PARENT) for s in smi])
    assert np.array_equal(fitted.predict(F, D, smi)[0], restored.predict(F, D, smi)[0])
    names = [a.path for a in sink.client.list_artifacts(run.mlflow_run_id)]
    assert "model.pt" in names
    assert len(sink.client.get_metric_history(run.mlflow_run_id, "train_loss")) == 12


def test_pretraining_and_fine_tuning_are_tied_by_lineage_and_contamination_is_recorded(tmp_path, sink):
    pytest.importorskip("torch")
    from smeltery.propose import labelsets as ls
    from smeltery.propose.neural import NeuralSurrogate

    pool = _pool()
    big = ls.make_labelset([(s, _label(s), None) for s in pool[:12]])
    make = lambda: NeuralSurrogate(hidden=16, ffn_hidden=16, n_members=2, epochs=6, pretrain_epochs=6, warmup=2)  # noqa: E731
    prun, pre = tr.track_pretrain(tmp_path / "runs", big, make, parent_smiles=PARENT, sink=sink)
    prec = schema.read(prun.run_dir)
    assert prec.family.startswith("pretrain:") and (prun.run_dir / "pretrained.pt").exists()
    assert any(d.sha256 == big.sha256 for d in prec.data)  # the run's data IS the label set's digest
    assert "pretrained.pt" in (prun.run_dir / "attestation" / "digests.json").read_text()
    loaded = NeuralSurrogate.load(prun.run_dir / "pretrained.pt")
    hist = [
        ScoredCandidate(smiles=s, name=s, score=_label(s), uncertainty=1.0, n_poses=3, iteration=0) for s in pool[8:16]
    ]  # four of these were in the pretraining set
    frun, _ = tr.track_fit(tmp_path / "runs", hist, lambda: loaded, parent_smiles=PARENT, sink=sink)
    data = schema.read(frun.run_dir).ext[tr.SCHEMA_EXT]["data"]
    assert data["pretrained_on"]["data_sha256"] == big.sha256 and data["pretrain_overlap_with_data"] == 4


def test_pretraining_on_mixed_solvents_records_them_and_fine_tunes_in_one(tmp_path):
    pytest.importorskip("torch")
    from smeltery.propose import labelsets as ls
    from smeltery.propose.neural import NeuralSurrogate

    pool = _pool()
    rows = [
        (s, _label(s) + 6.0 * k, None, so) for k, so in enumerate(["hexane", "acetonitrile", "water"]) for s in pool[:8]
    ]
    big = ls.make_labelset(rows)
    assert len(big) == 24
    make = lambda: NeuralSurrogate(hidden=16, ffn_hidden=16, n_members=2, epochs=6, pretrain_epochs=6, warmup=2)  # noqa: E731
    prun, pre = tr.track_pretrain(tmp_path / "runs", big, make, parent_smiles=PARENT)
    assert schema.read(prun.run_dir).ext[tr.SCHEMA_EXT]["data"]["solvents"] == ["acetonitrile", "hexane", "water"]
    hist = [
        ScoredCandidate(smiles=s, name=s, score=_label(s) + 6.0, uncertainty=1.0, n_poses=3, iteration=0)
        for s in pool[8:14]
    ]
    frun, fitted = tr.track_fit(tmp_path / "runs", hist, lambda: pre, parent_smiles=PARENT, solvent="acetonitrile")
    assert schema.read(frun.run_dir).ext[tr.SCHEMA_EXT]["data"]["solvent"] == "acetonitrile"
    from smeltery.propose.features import featurize, stack

    F, D = stack([featurize(c.smiles, PARENT, solvent="acetonitrile") for c in hist])
    mean, sd = fitted.predict(F, D, [c.smiles for c in hist])
    assert np.isfinite(mean).all() and (sd > 0).all()
