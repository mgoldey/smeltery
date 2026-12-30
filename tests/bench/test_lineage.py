"""Lineage of a paired ΔΔE: the endpoint joins the record's own fields and computes no number."""

from __future__ import annotations

import json

import pytest

from bench.conftest import record_path


def test_lineage_numbers_are_the_records_own(run_dir, client_for):
    client, _ = client_for(run_dir)
    rec = json.loads(record_path(run_dir).read_text())
    res = rec["results"]
    body = client.get("/api/runs/0/lineage", params={"candidate": "4-Br"})
    assert body.status_code == 200, body.text
    j = body.json()
    assert (j["candidate"], j["quantity"], j["parent"]) == ("4-Br", "dE_int", "benzoic")
    assert j["mean"] == res["paired_ddE"]["4-Br"]["mean"]
    assert j["sem"] == res["paired_ddE"]["4-Br"]["sem"] and j["n"] == 4
    vals, pvals = res["per_pose"]["4-Br"]["dE_int"], res["per_pose"]["benzoic"]["dE_int"]
    assert [p["value"] for p in j["poses"]] == vals
    assert [p["parent_value"] for p in j["poses"]] == pvals
    for p in j["poses"]:
        assert p["difference"] == p["value"] - p["parent_value"]
    assert j["field"]["n_charges"] == len(res["field"])
    assert j["digest"] == rec["input_digest"] and j["started_utc"] == rec["started_utc"]
    assert j["engine"] == rec["ferric"] and j["calcs"] == res["calcs"]
    steps = {s["stage"]: s for s in j["steps"]}
    assert steps["poses"]["seconds"] == 0.5 and steps["poses"]["kind"] == "pair"
    assert steps["field_interaction"]["kind"] == "measure" and steps["field_interaction"]["seconds"] == 1.5
    assert steps["field_interaction"]["settings"] == {"basis": "sto-3g", "name": "field_interaction"}
    assert [s["stage"] for s in j["steps"]] == ["poses", "pocket", "field_interaction"]


def test_a_run_from_before_provenance_lists_what_it_did_not_record(run_dir, client_for):
    p = record_path(run_dir)
    rec = json.loads(p.read_text())
    rec.pop("smeltery", None)
    rec["results"].pop("config", None)
    rec["results"].pop("calcs", None)
    p.write_text(json.dumps(rec))
    client, _ = client_for(run_dir)
    r = client.get("/api/runs/0/lineage", params={"candidate": "4-Br"})
    assert r.status_code == 200, r.text
    j = r.json()
    assert {"smeltery", "config", "calcs"} <= set(j["missing"])
    assert j["smeltery"] is None and j["config"] is None and j["calcs"] is None


@pytest.mark.parametrize("candidate,status", [("benzoic", 409), ("nope", 404)])
def test_the_parent_and_unknown_candidates_are_refused(run_dir, client_for, candidate, status):
    client, _ = client_for(run_dir)
    assert client.get("/api/runs/0/lineage", params={"candidate": candidate}).status_code == status


def test_an_incomplete_run_is_refused(incomplete_run_dir, client_for):
    client, _ = client_for(incomplete_run_dir)
    assert client.get("/api/runs/0/lineage", params={"candidate": "4-Br"}).status_code == 409


def test_the_run_s_own_half_is_served_without_naming_a_candidate(run_dir, client_for):
    """`candidate` is optional. The steps, their seconds and the run's provenance belong to the run and not to any
    candidate, so a screen that wants the ladder's timings no longer has to name one it has no other use for."""
    client, _ = client_for(run_dir)
    got = client.get("/api/runs/0/lineage")
    assert got.status_code == 200, got.text
    j = got.json()
    assert j["candidate"] is None  # what tells this body from a candidate's
    assert {s["stage"]: s["seconds"] for s in j["steps"]} == {"poses": 0.5, "pocket": 0.01, "field_interaction": 1.5}


def test_the_run_s_own_half_is_exactly_what_a_candidate_s_answer_already_carried(run_dir, client_for):
    """Naming no candidate takes nothing else away and adds nothing: it is the same join, minus the four fields
    that belong to a candidate."""
    client, _ = client_for(run_dir)
    j = client.get("/api/runs/0/lineage").json()
    named = client.get("/api/runs/0/lineage", params={"candidate": "4-Br"}).json()
    assert set(named) - set(j) == {"mean", "sem", "n", "poses"}
    assert set(j) - set(named) == set()
    for key in set(j) - {"candidate"}:
        assert j[key] == named[key], key


def test_the_run_s_own_half_refuses_an_incomplete_run(incomplete_run_dir, client_for):
    """An incomplete record is refused whether or not a candidate is named: the run itself is the reason."""
    client, _ = client_for(incomplete_run_dir)
    assert client.get("/api/runs/0/lineage").status_code == 409


def _lineage_with(run_dir, client_for, edit):
    p = record_path(run_dir)
    rec = json.loads(p.read_text())
    edit(rec)
    p.write_text(json.dumps(rec))
    client, _ = client_for(run_dir)
    r = client.get("/api/runs/0/lineage", params={"candidate": "4-Br"})
    assert r.status_code == 200, r.text
    return r.json()


def test_stages_join_to_tiers_under_the_names_smeltery_run_records(run_dir, client_for):
    def edit(rec):
        rec["tiers"].insert(1, {"name": "gfn2", "charge": 0})
        rec["results"]["stages"].insert(
            1, {"stage": "xtb", "kind": "gate", "summary": "", "candidates_in": 4, "candidates_out": 4, "seconds": 2.0}
        )

    j = _lineage_with(run_dir, client_for, edit)
    steps = {s["stage"]: s for s in j["steps"]}
    assert steps["poses"]["settings"] == {"name": "paired_poses", "n_poses": 4}
    assert steps["xtb"]["settings"] == {"name": "gfn2", "charge": 0}
    assert not [m for m in j["missing"] if m.startswith("steps.")]


def test_a_stage_without_a_tier_is_empty_but_a_missing_tier_is_none_and_named(run_dir, client_for):
    def edit(rec):
        rec["tiers"] = [t for t in rec["tiers"] if t["name"] != "paired_poses"]

    j = _lineage_with(run_dir, client_for, edit)
    steps = {s["stage"]: s for s in j["steps"]}
    assert steps["pocket"]["settings"] == {}  # no tier by design
    assert steps["poses"]["settings"] is None  # should have one; the record lacks it
    assert "steps.poses.settings" in j["missing"]
    assert "steps.pocket.settings" not in j["missing"]


def test_a_registered_stage_without_a_tier_is_not_missing(run_dir, client_for):
    """Which stages have no tier comes from the method registry: a new tier-less method needs no edit here."""
    from smeltery.methods import MethodSpec, register, unregister

    register(MethodSpec("lineage_probe", "Probe", "check", "gate", step="checks", order=66))
    try:

        def edit(rec):
            rec["results"]["stages"].insert(
                1,
                {"stage": "lineage_probe", "kind": "gate", "summary": "", "candidates_in": 4, "candidates_out": 4},
            )

        j = _lineage_with(run_dir, client_for, edit)
    finally:
        unregister("lineage_probe")
    steps = {s["stage"]: s for s in j["steps"]}
    assert steps["lineage_probe"]["settings"] == {}
    assert "steps.lineage_probe.settings" not in j["missing"]


def test_stage_names_map_to_tiers_from_the_registry():
    """`poses` and `xtb` are logged under the method's section and gate key; the tier name is MethodSpec.tier."""
    from smeltery.bench.api.lineage import stage_tier
    from smeltery.methods import MethodSpec, register, unregister

    names = stage_tier()
    assert names["poses"] == "paired_poses" and names["xtb"] == "gfn2" and names["docking"] == "docking"
    register(MethodSpec("tier_probe", "Probe", "check", "gate", step="checks", order=67, tier="probe_tier"))
    try:
        assert stage_tier()["tier_probe"] == "probe_tier"
    finally:
        unregister("tier_probe")
