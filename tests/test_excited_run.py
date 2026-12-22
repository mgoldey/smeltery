"""`smeltery run` on an `[excited_states]` config (smeltery.excited_run): validation, plan, and one real run."""

from __future__ import annotations

import copy
import json
import subprocess
import sys

import pytest

from smeltery import excited_run
from smeltery.config import ConfigError, validate_config
from smeltery.gui.pipeline import Pipeline
from smeltery.run_view import load_run
from smeltery.toml_write import dumps

CFG = {
    "campaign": "tiny-excited",
    "parent": "butadiene",
    "candidates": {"butadiene": "C=CC=C", "hexatriene": "C=CC=CC=C", "acrolein": "C=CC=O"},
    "excited_states": {
        "target_nm": 250.0,
        "preset": "cis-sto3g",
        "n_roots": 4,
        "n_conformers": 1,
        "seed": 7,
    },
    "cut": {"keep": 1, "floor": 5.0},
}

CALIBRATED = {
    "target_nm": 520.0,
    "preset": "tda-b3lyp-svp",
    "solvent": "dichloromethane",
    "n_roots": 12,
    "n_conformers": 1,
    "geometry_optimization": "pbe-svp",
    "band": "first",
    "f_bright": 0.1,
}


def cfg(**changes) -> dict:
    c = copy.deepcopy(CFG)
    for k, v in changes.items():
        c[k] = v
    return c


def test_a_valid_excited_config_needs_no_pocket():
    validate_config(cfg())


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"pocket": {"sites": [{"q": 1.0, "atom": 0, "distance": 3.0}]}}, "cannot be combined with [pocket]"),
        ({"excited_states": {**CFG["excited_states"], "target_nm": None}}, "target_nm must be a wavelength"),
        ({"excited_states": {**CFG["excited_states"], "colour": "red"}}, "unknown keys ['colour']"),
        ({"cut": {"keep": 1}}, "no measured systematic floor"),
        ({"excited_states": {**CFG["excited_states"], "band": "reddest"}}, "band"),
    ],
)
def test_the_validator_refuses(change, says):
    with pytest.raises(ConfigError, match=None) as e:
        validate_config(cfg(**change))
    assert says in str(e.value)


def test_the_calibrated_tier_brings_its_own_floor():
    plan = excited_run.build(cfg(excited_states=CALIBRATED, cut={"keep": 1}))
    assert plan.floor == 31.0
    assert "systematic_floor" in plan.floor_source
    assert plan.inputs["excited_states"] == {
        "target_nm": 520.0,
        "quantity": "target_offset_nm",
        "band": "lambda_max_nm",
    }


def test_an_explicit_floor_is_said_to_be_unmeasured():
    plan = excited_run.build(cfg())
    assert plan.floor == 5.0
    assert "unmeasured" in plan.floor_source


def test_the_target_is_part_of_the_digest():
    a = excited_run.build(cfg()).input_digest
    b = excited_run.build(cfg(excited_states={**CFG["excited_states"], "target_nm": 300.0})).input_digest
    assert a != b


def test_the_pipeline_editor_reads_it_as_two_stages_and_round_trips():
    p = Pipeline.from_config(cfg())
    assert p.keys() == ["excited_states", "cut"]
    assert [i for i in p.check() if i.level == "error"] == []
    assert p.to_config()["excited_states"] == CFG["excited_states"]


def test_plan_prints_the_digest_the_run_record_carries(tmp_path):
    path = tmp_path / "c.toml"
    path.write_text(dumps(cfg()))
    out = subprocess.run(
        [sys.executable, "-m", "smeltery", "run", str(path), "--plan"], capture_output=True, text=True, check=True
    ).stdout
    assert f"input_digest {excited_run.build(cfg()).input_digest}" in out


#: lambda_max per molecule the fake tier reports; a real CIS/STO-3G band for these lies below the 250 nm window.
BANDS = {"butadiene": 217.0, "hexatriene": 258.0, "acrolein": 210.0}


def fake_run(self, cands, ctx=None):
    for c in cands:
        c.per_pose["lambda_max_nm"] = [BANDS[c.name]]
        for q in ("E_max_eV", "S1_eV"):
            c.per_pose[q] = [1239.84 / BANDS[c.name]]
        for q in ("f_max", "f_S1"):
            c.per_pose[q] = [0.5]


def test_the_config_keys_are_the_editor_knobs():
    from smeltery.methods import registry

    knobs = {p.name for p in registry()["excited_states"].params}
    assert knobs == excited_run.TIER_KEYS | excited_run.OWN_KEYS


def test_a_run_writes_the_contract_record(tmp_path, monkeypatch):
    from smeltery import excited_record
    from smeltery.excited import ExcitedStates

    monkeypatch.setattr(ExcitedStates, "run", fake_run)
    monkeypatch.setattr(excited_record, "from_candidate", lambda c, t, **kw: {"schema": "x", "name": c.name})
    monkeypatch.setattr(excited_record, "write_jsonl", lambda p, recs: p.write_text("".join("{}\n" for _ in recs)))
    plan = excited_run.build(cfg())
    path, rec, res = excited_run.run(plan, tmp_path)
    assert path.name == f"run-{plan.input_digest[:12]}.json"
    assert (tmp_path / "excited.jsonl").read_text().count("\n") == 3
    run = load_run(tmp_path)
    assert run.quantity == "target_offset_nm" and run.unit == "nm"
    assert set(run.analogues) == {"hexatriene", "acrolein"}
    r = json.loads(path.read_text())["results"]
    for name, d in r["paired_ddE"].items():
        off = r["per_pose"][name]["target_offset_nm"][0] - r["per_pose"]["butadiene"]["target_offset_nm"][0]
        assert d["mean"] == pytest.approx(off) and d["sem"] == 0.0
    assert r["paired_ddE"]["hexatriene"]["mean"] == pytest.approx(8.0 - 33.0)
    assert r["paired_ddE"]["acrolein"]["mean"] == pytest.approx(40.0 - 33.0)
    assert res.survivors == ["hexatriene"]
    assert not run.has_pose_output


FERRIC = {"version": "0.1.0rc15", "commit": None, "dirty": False, "provenance": "VERIFIED (index)"}
VERIFIED = {"smeltery_source_sha256": "s", "python": "3", "numpy": "2", "ferric": FERRIC}


def test_a_failed_run_resumes_from_the_stage_store(tmp_path, monkeypatch):
    from smeltery import excited_record, reuse
    from smeltery.excited import ExcitedStates

    computed: list[str] = []
    fail = {"on": True}

    def counting(self, cands, ctx=None):
        computed.extend(c.name for c in cands)
        if fail["on"] and cands[0].name == "acrolein":
            raise excited_run.ExcitedStateError("acrolein pose 0: out of memory")
        fake_run(self, cands, ctx)

    monkeypatch.setattr(reuse, "identity", lambda: VERIFIED)
    monkeypatch.setattr(ExcitedStates, "run", counting)
    monkeypatch.setattr(excited_record, "from_candidate", lambda c, t, **kw: {"schema": "x", "name": c.name})
    monkeypatch.setattr(excited_record, "write_jsonl", lambda p, recs: p.write_text("".join("{}\n" for _ in recs)))
    store = reuse.StageStore(tmp_path / "store")

    def go(config, out):
        return excited_run.run(excited_run.build(config), out, stages=reuse.RunStages(out, store))

    with pytest.raises(excited_run.StageError, match="out of memory"):
        go(cfg(), tmp_path / "a")
    assert computed == ["butadiene", "hexatriene", "acrolein"]
    computed.clear()
    fail["on"] = False
    _, rec, res = go(cfg(), tmp_path / "b")
    assert computed == ["acrolein"]  # the two finished molecules came from the store
    reused = rec.results["reuse"]
    assert [(e.get("item"), e["reused"]) for e in reused["stages"]] == [
        ("butadiene", True), ("hexatriene", True), ("acrolein", False), (None, False)  # the last is the cut
    ]  # fmt: skip
    assert reused["reused"] == 2 and reused["reusable"] == 3
    assert res.survivors == ["hexatriene"]
    # another tier setting, or another parent, is another key: nothing is reused
    for other in (
        cfg(excited_states={**CFG["excited_states"], "n_roots": 5}),
        cfg(parent="hexatriene"),
    ):
        computed.clear()
        go(other, tmp_path / "c")
        assert computed == ["butadiene", "hexatriene", "acrolein"]


def test_without_a_store_the_record_has_no_reuse(tmp_path, monkeypatch):
    from smeltery import excited_record
    from smeltery.excited import ExcitedStates

    monkeypatch.setattr(ExcitedStates, "run", fake_run)
    monkeypatch.setattr(excited_record, "from_candidate", lambda c, t, **kw: {"schema": "x", "name": c.name})
    monkeypatch.setattr(excited_record, "write_jsonl", lambda p, recs: p.write_text("".join("{}\n" for _ in recs)))
    _, rec, _ = excited_run.run(excited_run.build(cfg()), tmp_path)
    assert "reuse" not in rec.results
