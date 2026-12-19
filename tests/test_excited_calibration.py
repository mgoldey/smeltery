"""The `[calibration]` step (smeltery.excited_calibration), `smeltery new` (smeltery.pipeline_new) and
`smeltery al run --config`: a pipeline that calibrates itself, and is started and changed from the command line."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import pytest

from smeltery import excited_calibration as ec
from smeltery import excited_run
from smeltery.config import ConfigError, load_config

PIPELINE = """# a calibrated toy pipeline
campaign = "toy"
parent = "p"

[candidates]
p = "C=CC=C"
a = "C=CC=CC=C"
b = "CCC=CC(C)=O"

[excited_states]
target_nm = 250.0
preset = "cis-sto3g"
n_roots = 4
n_conformers = 1

[cut]
keep = 1

[calibration]
reference = "reference.csv"
"""

REFERENCE = """# toy lab bands
name,smiles,lambda_max_nm,class
r1,C=CC=CC,230,diene
r2,CC=CC=CC,240,diene
r3,C=CC=CC=CC,280,triene
r4,CC=CC=CC=CC,290,triene
r5,C=CC(C)=O,210,enone
r6,CC=CC(C)=O,214,enone
"""

#: The computed band of every molecule, by SMILES: each reference sits exactly 10 nm blue of its lab band.
COMPUTED = {
    "C=CC=C": 215.0,
    "C=CC=CC=C": 255.0,
    "CCC=CC(C)=O": 190.0,
    "C=CC=CC": 220.0,
    "CC=CC=CC": 230.0,
    "C=CC=CC=CC": 270.0,
    "CC=CC=CC=CC": 280.0,
    "C=CC(C)=O": 200.0,
    "CC=CC(C)=O": 204.0,
}


def fake_run(self, cands, ctx=None):
    for c in cands:
        band = COMPUTED[c.smiles]
        c.per_pose["lambda_max_nm"] = [band]
        for q in ("E_max_eV", "S1_eV"):
            c.per_pose[q] = [1239.84 / band]
        for q in ("f_max", "f_S1"):
            c.per_pose[q] = [0.5]


@pytest.fixture
def folder(tmp_path) -> Path:
    d = tmp_path / "toy"
    d.mkdir()
    (d / "pipeline.toml").write_text(PIPELINE)
    (d / "reference.csv").write_text(REFERENCE)
    return d


@pytest.fixture
def fake_tier(monkeypatch):
    from smeltery import excited_record
    from smeltery.excited import ExcitedStates

    monkeypatch.setattr(ExcitedStates, "run", fake_run)
    monkeypatch.setattr(excited_record, "from_candidate", lambda c, t, **kw: {"schema": "x", "smiles": c.smiles})
    monkeypatch.setattr(excited_record, "write_jsonl", lambda p, recs: p.write_text("{}\n" * len(recs)))


def refs(rows):
    return [ec.Reference(n, "C", lab, cls) for n, lab, cls in rows]


S = {"max_loo_spread_nm": 5.0, "min_references": 5}


# ------------------------------------------------------------------------------------------- the fit and checks


def test_a_constant_error_is_removed_exactly_and_every_check_passes():
    rs = refs([(f"r{i}", 400.0 + 20 * i, None) for i in range(6)])
    cal = ec.fit(rs, {r.name: r.lambda_max_nm - 12.0 for r in rs}, S)
    assert cal.shift_nm == pytest.approx(12.0)
    assert cal.mae_after_nm == pytest.approx(0.0) and cal.loo_mae_nm == pytest.approx(0.0)
    assert cal.slope == pytest.approx(1.0) and cal.passed


def test_an_error_that_grows_with_the_band_fails_the_constant_shift_check():
    rs = refs([(f"r{i}", 400.0 + 20 * i + (3 if i % 2 else -3), None) for i in range(8)])
    cal = ec.fit(rs, {r.name: (r.lambda_max_nm - 200.0) / 1.5 + 200.0 for r in rs}, S)
    check = {c.name: c for c in cal.checks}["constant_shift"]
    assert not check.passed and check.value == pytest.approx(1.5, abs=0.1)


def test_one_outlier_fails_leave_one_out_stability():
    rs = refs([(f"r{i}", 400.0, None) for i in range(5)] + [("odd", 560.0, None)])
    cal = ec.fit(rs, {r.name: 400.0 for r in rs}, S)
    assert not {c.name: c for c in cal.checks}["loo_stability"].passed
    assert cal.loo_mae_nm > cal.mae_after_nm  # out of sample is worse than in sample


def test_a_class_the_shift_does_not_fit_is_flagged_with_its_residual():
    rs = refs([(f"a{i}", 400.0 + i, "a") for i in range(6)] + [(f"b{i}", 500.0 + i, "b") for i in range(3)])
    computed = {r.name: r.lambda_max_nm - (10.0 if r.cls == "a" else 70.0) for r in rs}
    cal = ec.fit(rs, computed, S)
    assert set(cal.flagged) == {"a", "b"}
    assert cal.flagged["b"] == pytest.approx(40.0)  # 70 - the shift of 30
    assert not {c.name: c for c in cal.checks}["per_class"].passed


def test_too_few_references_fail_coverage():
    rs = refs([(f"r{i}", 400.0 + i, None) for i in range(3)])
    assert not {c.name: c for c in ec.fit(rs, {r.name: 390.0 for r in rs}, S).checks}["coverage"].passed


@pytest.mark.parametrize(
    ("text", "says"),
    [
        ("name,smiles\nx,C\n", "needs columns"),
        ("name,smiles,lambda_max_nm\nx,C,blue\n", "not a number"),
        ("name,smiles,lambda_max_nm\nx,C,400\nx,CC,410\n", "empty or repeated"),
        ("name,smiles,lambda_max_nm\nx,not-a-smiles,400\n", "not a SMILES"),
    ],
)
def test_a_bad_reference_table_is_refused(text, says):
    with pytest.raises(ConfigError, match=says):
        ec.read_reference(text)


# ------------------------------------------------------------------------------------------- in smeltery run


def test_calibrating_on_a_candidate_is_refused(folder):
    (folder / "reference.csv").write_text(REFERENCE + "loop,CCC=CC(C)=O,200,enone\n")
    with pytest.raises(ConfigError, match="circular"):
        excited_run.build(load_config(folder / "pipeline.toml"))


def test_calibration_needs_an_excited_state_pipeline():
    from smeltery.methods import registry

    with pytest.raises(ConfigError, match="needs \\[excited_states\\]"):
        registry()["calibration"].validate({"calibration": {"reference": "r"}})


def test_a_calibrated_run_shifts_the_bands_and_measures_its_floor(folder, fake_tier, tmp_path):
    plan = excited_run.build(load_config(folder / "pipeline.toml"))
    path, rec, res = excited_run.run(plan, tmp_path / "out")
    r = rec.results
    cal = r["calibration"]
    assert cal["shift_nm"] == pytest.approx(10.0) and cal["passed"]
    assert rec.inputs["floor"]["value"] == pytest.approx(cal["loo_mae_nm"]) == pytest.approx(0.0)
    assert rec.inputs["floor"]["source"] == excited_run.CALIBRATED_FLOOR
    assert [x["name"] for x in rec.inputs["calibration"]["reference"]] == ["r1", "r2", "r3", "r4", "r5", "r6"]
    # the ranking is on the calibrated band: 255 + 10 = 265 is 15 nm from 250, the parent 225 is 25 nm from it
    assert r["per_pose"]["a"]["lambda_calibrated_nm"] == [265.0]
    assert r["paired_ddE"]["a"]["mean"] == pytest.approx(15.0 - 25.0)
    assert cal["nearest"]["a"]["class"] == "triene"
    assert path.name == f"run-{rec.input_digest[:12]}.json"
    assert "calibration: shift +10.0 nm" in excited_run.format_table(plan, rec, res)


def test_a_reference_dye_with_no_band_is_left_out_and_said_to_be(folder, fake_tier, tmp_path, monkeypatch):
    monkeypatch.setitem(COMPUTED, "C=CC=CC", float("nan"))  # r1: no bright root in the window
    plan = excited_run.build(load_config(folder / "pipeline.toml"))
    _, rec, res = excited_run.run(plan, tmp_path / "out")
    cal = rec.results["calibration"]
    assert cal["n"] == 5 and set(cal["skipped"]) == {"r1"}
    assert "left out r1" in excited_run.format_table(plan, rec, res)


def test_a_flagged_class_widens_its_candidates_uncertainty(folder, fake_tier, tmp_path, monkeypatch):
    monkeypatch.setitem(COMPUTED, "C=CC(C)=O", 160.0)  # the enones now sit 50 nm blue, the rest about 10
    monkeypatch.setitem(COMPUTED, "CC=CC(C)=O", 166.0)
    monkeypatch.setitem(COMPUTED, "CC=CC=CC", 233.0)
    monkeypatch.setitem(COMPUTED, "CC=CC=CC=CC", 276.0)
    plan = excited_run.build(load_config(folder / "pipeline.toml"))
    _, rec, _ = excited_run.run(plan, tmp_path / "out")
    cal = rec.results["calibration"]
    assert cal["flagged"]["enone"] == max(cal["flagged"].values())
    assert cal["nearest"]["b"]["class"] == "enone"
    extra = cal["extra_sem_nm"]  # the analogue's and the parent's, in quadrature, as every difference combines them
    assert rec.results["paired_ddE"]["b"]["sem"] == pytest.approx(math.hypot(extra["b"], extra.get("p", 0.0)))


# ------------------------------------------------------------------------------------------- smeltery new


def test_new_copies_a_pipeline_with_its_inputs_and_keeps_its_comments(folder, tmp_path):
    from smeltery.pipeline_new import make

    path, did = make(tmp_path / "copy", str(folder), sets=["excited_states.target_nm=300", "cut.z=3.0"])
    text = path.read_text()
    assert text.startswith("# a calibrated toy pipeline")
    assert (tmp_path / "copy" / "reference.csv").read_text() == REFERENCE
    cfg = load_config(path)
    assert cfg["excited_states"]["target_nm"] == 300 and cfg["cut"]["z"] == 3.0
    assert did == ["from " + str(folder), "set excited_states.target_nm = 300", "set cut.z = 3.0"]


def test_new_takes_the_best_candidates_of_a_run_and_keeps_the_parent(folder, tmp_path):
    from smeltery.pipeline_new import make

    run = tmp_path / "run"
    run.mkdir()
    rec = {
        "inputs": {"candidates": {"p": "C=CC=C", "x": "CCC=O", "y": "CCCC=O", "z": "CCCCC=O"}},
        "results": {"paired_ddE": {"x": {"mean": 3.0}, "y": {"mean": -5.0}, "z": {"mean": 1.0}}},
    }
    (run / "run-abc.json").write_text(json.dumps(rec))
    path, _ = make(tmp_path / "top", str(folder), candidates_from=str(run), top=2)
    cfg = load_config(path)
    assert list(cfg["candidates"]) == ["p", "y", "z"]
    assert cfg["cut"]["keep"] == 1


def test_new_reads_an_active_learning_loop_best_first(folder, tmp_path):
    from smeltery.pipeline_new import ranked_candidates

    loop = tmp_path / "loop"
    loop.mkdir()
    its = [
        {"candidates": [{"name": "c0", "smiles": "CCO", "score": 9.0}, {"name": "c1", "smiles": "CCN", "score": None}]},
        {"candidates": [{"name": "c2", "smiles": "CCC", "score": 2.0}]},
    ]
    (loop / "al-manifest.json").write_text(json.dumps({"iterations": its}))
    assert [n for n, _, _ in ranked_candidates(str(loop))] == ["c2", "c0"]


@pytest.mark.parametrize(
    ("kw", "says"),
    [
        ({"drop": ["p"]}, "that is the parent"),
        ({"drop": ["nope"]}, "no such candidate"),
        ({"top": 2}, "--candidates-from"),
        ({"sets": ["excited_states.colour=1"]}, "does not check"),
        ({"add": ["loop=C=CC(C)=O"]}, "circular"),
    ],
)
def test_new_refuses(folder, tmp_path, kw, says):
    from smeltery.pipeline_new import NewRefused, make

    with pytest.raises(NewRefused, match=says):
        make(tmp_path / "bad", str(folder), **kw)
    assert not (tmp_path / "bad" / "pipeline.toml").exists()


def test_new_from_a_prebuilt_by_name(tmp_path):
    from smeltery.pipeline_new import make

    path, _ = make(tmp_path / "azo", "azo-dyes", sets=["excited_states.target_nm=600"])
    assert (tmp_path / "azo" / "reference.csv").is_file() and not (tmp_path / "azo" / "run").exists()
    assert load_config(path)["excited_states"]["target_nm"] == 600


def test_new_puts_a_pipeline_in_a_bench_workspace_and_copies_it_back_out(folder, tmp_path, capsys):
    from smeltery.pipeline_new import main, make

    root = tmp_path / "ws"
    assert main(["mine", "--bench", str(root), "--from", str(folder), "--set", "excited_states.target_nm=300"]) == 0
    there = root / "pipelines" / "mine"
    assert sorted(f.name for f in there.iterdir()) == ["config.toml", "reference.csv"]
    assert "in Bench" in capsys.readouterr().out
    path, _ = make(tmp_path / "back", str(there))  # a workspace pipeline is a source too, its config not an input
    assert sorted(f.name for f in path.parent.iterdir()) == ["pipeline.toml", "reference.csv"]
    assert load_config(path)["excited_states"]["target_nm"] == 300


def test_new_refuses_a_bench_name_bench_would_not_list(folder, tmp_path):
    from smeltery.pipeline_new import main

    with pytest.raises(SystemExit):
        main(["Not A Name", "--bench", str(tmp_path), "--from", str(folder)])


def test_new_continues_from_a_run_folder_with_its_staged_inputs(folder, fake_tier, tmp_path):
    from smeltery import run_inputs
    from smeltery.pipeline_new import make

    out = tmp_path / "run"
    out.mkdir()
    text, _ = run_inputs.stage_inputs((folder / "pipeline.toml").read_text(), folder, out)
    (out / "config.toml").write_text(text)  # what `smeltery run` writes: the config naming inputs/<sha>/reference.csv
    plan = excited_run.build(load_config(out / "config.toml"))
    excited_run.run(plan, out)
    path, _ = make(tmp_path / "next", str(out), sets=["excited_states.target_nm=310"])
    cfg = load_config(path)
    assert cfg["calibration"]["reference"].startswith("inputs/")
    assert (path.parent / cfg["calibration"]["reference"]).read_text() == REFERENCE
    assert excited_run.build(cfg).references


# ------------------------------------------------------------------------------------------- smeltery al --config


def test_al_takes_the_method_target_and_reference_from_a_pipeline(folder):
    from smeltery.al import AlError, _config_plan

    args = argparse.Namespace(
        config=str(folder / "pipeline.toml"),
        excited=None,
        reference_smiles=None,
        target_value=None,
        reference_name="reference",
        quantity="paired_ddE",
    )
    plan = _config_plan(args)
    assert args.reference_name == "p" and args.reference_smiles == "C=CC=C"
    assert args.quantity == "lambda_max_nm" and args.target_value == 250.0
    assert args.excited == plan.tier.method_tier()["id"] and len(plan.references) == 6
    args.excited, args.reference_smiles, args.target_value = None, None, 300.0
    with pytest.raises(AlError, match="drop --target-value"):
        _config_plan(args)
