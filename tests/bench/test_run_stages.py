"""The run's ladder with the settings each stage ran under: `use_cases.run_story` and `GET /runs/{id}/stages`."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from bench.conftest import run_id_of
from smeltery.bench.use_cases.run_story import stages
from smeltery.run_view import load_run

PREBUILT = Path(__file__).resolve().parents[2] / "src" / "smeltery" / "prebuilt"


def _run(name: str):
    out = PREBUILT / name / "run"
    return load_run(next(out.glob("run-*.json")))


def test_the_ladder_is_the_funnel_in_execution_order():
    got = stages(_run("docking"))
    assert [s.stage for s in got] == [
        "docking",
        "poses",
        "pocket",
        "parity",
        # G10 runs by default, so a record measured since it landed carries it. docking's was re-measured when
        # its parent changed to butanol, and the pre-G10 record it replaced had no field_clash stage.
        "field_clash",
        "posebusters",
        "forcefield",
        "field_interaction",
        "cut",
    ]
    assert [s.kind for s in got[:3]] == ["search", "pair", "field"]


def test_a_stage_is_labelled_by_the_catalog_not_by_its_key():
    by_stage = {s.stage: s for s in stages(_run("docking"))}
    # `poses` is the `paired_poses` method's config section: the join is on all four of a method's names.
    assert by_stage["poses"].label == "Paired poses"
    assert by_stage["docking"].label == "Dock the parent (Vina)"
    assert by_stage["field_interaction"].label == "Field interaction (ferric RHF)"


def test_a_tier_reports_the_settings_it_ran_under():
    by_stage = {s.stage: s for s in stages(_run("docking"))}
    scf = by_stage["field_interaction"]
    assert scf.settings_from == "tiers"
    knobs = {s.name: s.value for s in scf.settings}
    assert knobs["basis"] == "sto-3g"
    # the tier's own name is provenance, not a knob, so it is not shown beside the numbers
    assert "name" not in knobs
    assert scf.seconds is not None and scf.seconds > 0


def test_a_stage_without_a_tier_falls_back_to_its_config_section():
    by_stage = {s.stage: s for s in stages(_run("docking"))}
    pocket = by_stage["pocket"]
    assert pocket.settings_from == "inputs.pocket"
    assert {s.name for s in pocket.settings} >= {"input", "n_charges"}
    cut = by_stage["cut"]
    assert cut.settings_from == "inputs.cut"
    assert {s.name: s.value for s in cut.settings} == {"keep": 1, "z": 2.0}


def test_a_gate_switched_on_under_gates_reports_that_switch():
    by_stage = {s.stage: s for s in stages(_run("docking"))}
    assert by_stage["posebusters"].settings_from == "gates"
    assert [(s.name, s.value) for s in by_stage["posebusters"].settings] == [("posebusters", True)]


def test_a_stage_that_records_nothing_says_so_rather_than_showing_an_empty_table():
    parity = {s.stage: s for s in stages(_run("docking"))}["parity"]
    assert parity.settings == []
    assert parity.settings_from is None


def test_an_unranked_cut_is_marked_and_passes_no_one_on():
    cut = stages(_run("docking"))[-1]
    assert cut.stage == "cut" and cut.unranked is True
    assert cut.candidates_in == 2 and cut.candidates_out is None


def test_a_nested_setting_is_flattened_into_one_cell():
    dock = {s.stage: s for s in stages(_run("docking"))}["docking"]
    knobs = {s.name: s.value for s in dock.settings}
    # the docking box is a table in the record; a reader needs it on one line, not behind a second level of UI
    assert knobs["seeds"] == "7"
    assert isinstance(knobs.get("score_unit"), str)


def test_a_run_with_no_poses_has_its_own_short_ladder():
    got = stages(_run("azo-dyes"))
    assert [s.stage for s in got] == ["excited_states", "cut"]
    assert got[0].settings_from == "tiers"


def test_a_record_with_no_funnel_reports_no_stages(tmp_path: Path):
    """`load_run` refuses a record with no `results.funnel`, so this branch is only reachable from a record read
    some other way. It still returns nothing rather than raising, because an empty ladder is a readable answer."""
    src = next((PREBUILT / "benzoic-rhf" / "run").glob("run-*.json"))
    record = json.loads(src.read_text())
    record["results"].pop("funnel")
    out = tmp_path / src.name
    out.write_text(json.dumps(record))
    with pytest.raises(ValueError, match="no results.funnel"):
        load_run(out)

    class _Read:  # whatever read it, `stages` needs only the record
        def __init__(self, r):
            self.record = r

    assert stages(_Read(record)) == []


@pytest.mark.parametrize("name", ["benzoic-rhf", "benzoic-pbe", "docking", "structure", "azo-dyes"])
def test_every_prebuilt_run_reads_without_inventing_a_label(name: str):
    for s in stages(_run(name)):
        assert s.label and s.stage
        # a stage no method owns keeps its own key; it never gets a label from somewhere else
        assert s.settings_from is None or s.settings


# ---------------------------------------------------------------------------------- the route


def test_the_route_serves_the_ladder_with_what_the_cut_ranked_on(client_for, run_dir):
    client, _ = client_for(run_dir)
    got = client.get(f"/api/runs/{run_id_of(client)}/stages")
    assert got.status_code == 200, got.text
    body = got.json()
    assert body["quantity"] == "dE_int"
    assert body["unit"] == "kcal/mol"
    assert [s["stage"] for s in body["stages"]][-1] == "cut"
    for s in body["stages"]:
        assert s["label"]
        assert isinstance(s["settings"], list)
        assert s["settings_from"] is not None or s["settings"] == []


def test_the_route_refuses_an_unknown_run(client_for, run_dir):
    client, _ = client_for(run_dir)
    assert client.get("/api/runs/nope-nope/stages").status_code == 404


# ------------------------------------------------------------- what a stage takes and gives, in the catalog's words


def test_a_stage_says_what_it_takes_and_gives_in_the_catalog_s_words():
    by_stage = {s.stage: s for s in stages(_run("docking"))}
    scf = by_stage["field_interaction"]
    # the artefact sentences, not a gloss written beside the screen that shows them
    assert scf.takes == (
        "a paired pose ensemble for every candidate",
        "the pocket's point charges, in the poses' frame",
    )
    assert scf.gives == ("per-pose field interaction energy, kcal/mol",)
    assert scf.summary.startswith("dE_int = E(in field) - E(vacuum) per pose")


def test_a_gate_gives_nothing_and_says_so_as_an_empty_list():
    """A gate passes its candidates on unchanged, so it provides no artefact. That is a different fact from a stage
    whose method the catalog does not know, and both come back as an empty list: the screen says which it is from
    whether the stage has a label of its own."""
    parity = {s.stage: s for s in stages(_run("docking"))}["parity"]
    assert parity.takes == ("a paired pose ensemble for every candidate",)
    assert parity.gives == ()
    assert parity.summary


@pytest.mark.parametrize("name", ["benzoic-rhf", "benzoic-pbe", "docking", "structure", "azo-dyes"])
def test_every_sentence_a_stage_carries_comes_from_the_catalog(name: str):
    from smeltery.methods.catalog import ARTEFACTS

    sentences = set(ARTEFACTS.values())
    for s in stages(_run(name)):
        assert set(s.takes) <= sentences
        assert set(s.gives) <= sentences


def test_the_route_serves_what_each_stage_takes_and_gives(client_for, run_dir):
    client, _ = client_for(run_dir)
    body = client.get(f"/api/runs/{run_id_of(client)}/stages").json()
    by_stage = {s["stage"]: s for s in body["stages"]}
    assert by_stage["field_interaction"]["gives"] == ["per-pose field interaction energy, kcal/mol"]
    assert by_stage["cut"]["takes"] == ["per-pose field interaction energy, kcal/mol"]
    for s in body["stages"]:
        assert isinstance(s["takes"], list) and isinstance(s["gives"], list)
        assert isinstance(s["summary"], str)
