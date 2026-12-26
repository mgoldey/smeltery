"""The two reads behind the pipeline editor screen: the ladder and the palette.

Data source: a pipeline built here with `Pipeline.minimal` and written to TOML, so every expected value in these
tests follows from the method registry and the config in the test, not from a recorded run.

What is pinned here is what the screen promises its reader:

* a verdict is always about ONE chosen place, and says so in words that name it;
* what a block takes and gives is read in words, never as an artefact key;
* a count that comes from an earlier run is labelled with where it came from;
* the MMFF strain conflict with a pinned core is stated once, with the outcome in force marked.
"""

import tomllib

from smeltery.gui._toml import dumps
from smeltery.gui.pipeline import Pipeline

CANDS = {"benzoic": "OC(=O)c1ccccc1", "4-F": "OC(=O)c1ccc(F)cc1"}


def pipeline(*add: str) -> Pipeline:
    """The minimal pipeline the CLI accepts, plus `add`: a pocket site and an explicit cut floor, because the field
    tier's own floor is unmeasured."""
    p = Pipeline.minimal("t", "benzoic", dict(CANDS))
    p.set("cut", keep=1, floor=0.0)
    p.set("pocket", site=[{"q": 1.0, "atom": 1, "from_atom": 2, "distance": 3.0}])
    for key in add:
        p.add(key)
    return p


def ladder(c, toml, **kw):
    r = c.post("/api/pipelines/ladder", json={"toml": toml, **kw})
    assert r.status_code == 200, r.text
    return r.json()


def palette(c, toml, at=None):
    r = c.post("/api/pipelines/palette", json={"toml": toml, "at": at})
    assert r.status_code == 200, r.text
    return r.json()


def block(data, key):
    (found,) = [b for b in data["blocks"] if b["key"] == key]
    return found


def offered(data, key):
    (found,) = [b for g in data["groups"] for b in g["blocks"] if b["key"] == key]
    return found


# ---------------------------------------------------------------------------------------------- the ladder


def test_the_ladder_is_the_stages_the_run_executes_with_one_place_between_each(client_for):
    c, _ = client_for()
    d = ladder(c, pipeline().to_toml())
    assert [b["key"] for b in d["blocks"]] == ["paired_poses", "pocket", "parity", "field_interaction", "cut"]
    # one place above the first stage, one below the last, one in each gap
    assert len(d["places"]) == len(d["blocks"]) + 1
    names = [x["name"] for x in d["places"]]
    assert names[0] == "after the inputs, before Paired poses"
    assert "after Pocket field, before Electron parity" in names
    assert names[-1] == "after Paired cut"


def test_a_place_is_named_for_the_stages_it_sits_between(client_for):
    c, _ = client_for()
    d = ladder(c, pipeline("forcefield").to_toml())
    by_id = {x["id"]: x for x in d["places"]}
    place = by_id["forcefield>field_interaction"]
    assert place["after"] == "forcefield" and place["before"] == "field_interaction"
    assert place["name"] == "after MMFF94 energy and strain, before Field interaction (ferric RHF)"


def test_the_inputs_row_carries_the_campaign_parent_and_candidates(client_for):
    c, _ = client_for()
    d = ladder(c, pipeline().to_toml())
    assert d["inputs"] == {"campaign": "t", "parent": "benzoic", "candidates": CANDS}


def test_a_stage_that_always_runs_is_shown_marked_implicit_not_hidden(client_for):
    """Electron parity is never placed, but it runs, so the ladder a reader checks has to show it."""
    c, _ = client_for()
    d = ladder(c, pipeline().to_toml())
    assert block(d, "parity")["implicit"] is True
    assert all(b["implicit"] is False for b in d["blocks"] if b["key"] != "parity")


def test_a_block_says_which_block_above_gives_what_it_reads(client_for):
    c, _ = client_for()
    d = ladder(c, pipeline().to_toml())
    measure = block(d, "field_interaction")
    assert {(f["text"], f["block"]) for f in measure["reads"]} == {
        ("a paired pose ensemble for every candidate", "paired_poses"),
        ("the pocket's point charges, in the poses' frame", "pocket"),
    }
    assert [(f["text"], f["block"]) for f in measure["read_by"]] == [
        ("per-pose field interaction energy, kcal/mol", "cut")
    ]


def test_a_block_nothing_reads_says_what_it_does_instead_of_showing_an_empty_row(client_for):
    c, _ = client_for()
    d = ladder(c, pipeline("forcefield").to_toml())
    (gives,) = block(d, "forcefield")["read_by"]
    assert gives["block"] is None and "max_strain_kcal" in gives["text"]


def test_every_knob_states_what_it_accepts(client_for):
    c, _ = client_for()
    d = ladder(c, pipeline().to_toml())
    knobs = {x["name"]: x for x in block(d, "cut")["params"]}
    assert knobs["keep"]["accepts"] == "a whole number" and knobs["keep"]["required"] is True
    assert knobs["z"]["accepts"] == "a number" and knobs["z"]["default"] == 2.0
    guess = {x["name"]: x for x in block(d, "field_interaction")["params"]}["guess_from"]
    assert guess["accepts"].startswith("one of ") and guess["choices"]


def test_a_block_names_the_engine_and_the_build_of_it_that_is_installed(client_for):
    c, _ = client_for()
    d = ladder(c, pipeline().to_toml())
    measure = block(d, "field_interaction")["identity"]
    assert measure["engine"] == "ferric" and "field" in measure["task"]
    assert measure["version"] and measure["version_basis"]


def test_an_engine_with_no_build_to_read_says_why_rather_than_showing_a_blank(client_for):
    """pdb2pqr30 is a program on PATH, not an installed distribution.

    The screen reads it through `smeltery.engines.identity`, the same ladder the run record uses, so where the
    program is there it shows the version the record would carry, and where it is not it says that instead of
    leaving a blank that reads as "no version".
    """
    c, _ = client_for()
    d = ladder(c, pipeline().to_toml())
    ident = block(d, "pocket")["identity"]
    assert ident["engine"] == "pdb2pqr"
    if ident["version"] is None:
        assert "not on PATH" in ident["version_basis"]
    else:
        assert ident["version_basis"]


def test_a_block_that_is_smelterys_own_arithmetic_names_no_engine(client_for):
    """The screen used to carry its own table, which named smeltery as the engine for the cut.

    Nothing runs: ranking the paired ddE is arithmetic over measurements already taken. The block says so in its
    note rather than the screen naming a program that was never started.
    """
    c, _ = client_for()
    d = ladder(c, pipeline().to_toml())
    ident = block(d, "cut")["identity"]
    assert ident["engine"] == "none declared" and ident["version"] is None
    assert "no engine runs" in ident["engine_note"]
    assert ident["task"]  # it still says what the block does


# ---------------------------------------------------------------------------------------------- the palette


def test_with_no_place_chosen_no_block_carries_a_verdict(client_for):
    """A verdict is about a place. Without one there is nothing to be right or wrong about, so there is none."""
    c, _ = client_for()
    d = palette(c, pipeline().to_toml())
    assert d["chosen"] is None
    assert all(b["verdict"] is None for g in d["groups"] for b in g["blocks"])


def test_every_verdict_names_the_chosen_place(client_for):
    c, _ = client_for()
    toml = pipeline().to_toml()
    place = ladder(c, toml)["places"][3]
    d = palette(c, toml, at=place["id"])
    assert d["chosen"]["id"] == place["id"]
    for g in d["groups"]:
        for b in g["blocks"]:
            assert place["name"] in b["verdict"]["text"], (b["key"], b["verdict"])


def test_the_chosen_place_survives_the_edit_that_renames_it(client_for):
    """A place is named for its two neighbours, so placing a block at one renames it. The reader has not moved --
    they are still looking just before the measurement -- so the place resolves to the one that took its position,
    and the palette goes on answering about it instead of falling silent at the moment the edit lands."""
    c, _ = client_for()
    before = pipeline()
    chosen = "parity>field_interaction"
    assert chosen in {x["id"] for x in ladder(c, before.to_toml())["places"]}

    after = pipeline("forcefield")  # MMFF strain, which the funnel runs before the measurement
    ids = {x["id"] for x in ladder(c, after.to_toml())["places"]}
    assert chosen not in ids, "this test is about an id the edit removed"

    d = palette(c, after.to_toml(), at=chosen)
    assert d["chosen"] is not None, "the chosen place vanished with the edit, so no block carries a verdict"
    assert d["chosen"]["before"] == "field_interaction", d["chosen"]
    assert offered(d, "forcefield")["verdict"]["text"].endswith("it is already in this run.")


def test_a_block_the_funnel_runs_elsewhere_does_not_fit_and_says_where_it_runs(client_for):
    c, _ = client_for()
    toml = pipeline().to_toml()
    places = {x["id"]: x for x in ladder(c, toml)["places"]}
    d = palette(c, toml, at=places["parity>field_interaction"]["id"])
    verdict = offered(d, "docking")["verdict"]
    assert verdict["fits"] is False
    assert verdict["text"] == (
        "Does not fit after Electron parity, before Field interaction (ferric RHF): "
        "the funnel runs this before Electron parity."
    )


def test_a_pose_check_fits_the_place_between_parity_and_the_measurement(client_for):
    c, _ = client_for()
    toml = pipeline().to_toml()
    d = palette(c, toml, at="parity>field_interaction")
    for key in ("posebusters", "forcefield", "field_clash"):
        assert offered(d, key)["verdict"] == {
            "fits": True,
            "text": "Fits after Electron parity, before Field interaction (ferric RHF).",
        }, key


def test_a_block_that_is_already_placed_says_so_for_the_chosen_place(client_for):
    c, _ = client_for()
    toml = pipeline().to_toml()
    d = palette(c, toml, at="parity>field_interaction")
    assert offered(d, "field_interaction")["placed"] is True
    assert offered(d, "field_interaction")["verdict"]["text"].endswith("it is already in this run.")


def test_a_block_that_cannot_share_a_run_names_the_one_in_the_way(client_for):
    c, _ = client_for()
    toml = pipeline().to_toml()
    d = palette(c, toml, at="parity>field_interaction")
    verdict = offered(d, "field_dft_interaction")["verdict"]
    assert verdict["fits"] is False
    assert "cannot share a run with Field interaction (ferric RHF), which is already placed" in verdict["text"]


def test_what_a_block_takes_and_gives_is_read_in_words_never_as_an_artefact_key(client_for):
    c, _ = client_for()
    d = palette(c, pipeline().to_toml())
    assert offered(d, "field_interaction")["takes"] == [
        "a paired pose ensemble for every candidate",
        "the pocket's point charges, in the poses' frame",
    ]
    assert offered(d, "field_interaction")["gives"] == ["per-pose field interaction energy, kcal/mol"]
    # Nothing in the palette's own words is a bare key from the catalog.
    words = [w for g in d["groups"] for b in g["blocks"] for w in b["takes"] + b["gives"]]
    assert not [w for w in words if w in ("poses", "field", "dE_int", "receptor", "survivors")]


def test_a_block_that_starts_from_the_inputs_says_what_it_reads_there(client_for):
    c, _ = client_for()
    d = palette(c, pipeline().to_toml())
    assert offered(d, "structure")["takes"] == ["a PDB code, an AFDB accession or a .pdb file"]


def test_each_group_is_a_step_and_counts_the_blocks_it_holds(client_for):
    c, _ = client_for()
    d = palette(c, pipeline().to_toml())
    assert [g["label"] for g in d["groups"]] == ["Active site", "Paired poses", "Pose checks", "ΔE_int", "Cut"]
    for g in d["groups"]:
        assert g["count"] == len(g["blocks"]) and g["count"] > 0


def test_an_unwired_tier_is_not_offered_a_place_it_could_never_fill(client_for):
    c, _ = client_for()
    d = palette(c, pipeline().to_toml(), at="parity>field_interaction")
    assert "qmmm" not in [b["key"] for g in d["groups"] for b in g["blocks"]]


def test_an_unknown_place_leaves_nothing_chosen_rather_than_judging_a_place_off_the_ladder(client_for):
    c, _ = client_for()
    d = palette(c, pipeline().to_toml(), at="no>such")
    assert d["chosen"] is None
    assert all(b["verdict"] is None for g in d["groups"] for b in g["blocks"])


# ---------------------------------------------------------------------------------------------- the conflict


def test_mmff_strain_states_its_conflict_with_the_pinned_core_once_with_the_outcome_in_force_marked(client_for):
    c, _ = client_for()
    d = ladder(c, pipeline("forcefield").to_toml())
    conflicts = [b["conflict"] for b in d["blocks"] if b["conflict"] is not None]
    assert len(conflicts) == 1
    (conflict,) = conflicts
    assert conflict["block"] == "forcefield" and conflict["with_block"] == "paired_poses"
    assert "pinned the common core" in conflict["sentence"]
    in_force = [o for o in conflict["outcomes"] if o["in_force"]]
    assert len(in_force) == 1 and in_force[0]["id"] == "pinned"
    assert {o["id"] for o in conflict["outcomes"]} == {"pinned", "relax_unmapped"}


def test_the_outcome_in_force_follows_the_config_and_each_carries_the_edit_that_sets_it(client_for):
    c, _ = client_for()
    p = pipeline("forcefield")
    p.set("paired_poses", relax_unmapped=True)
    d = ladder(c, p.to_toml())
    conflict = block(d, "forcefield")["conflict"]
    (in_force,) = [o for o in conflict["outcomes"] if o["in_force"]]
    assert in_force["id"] == "relax_unmapped"
    assert in_force["method"] == "paired_poses" and in_force["params"] == {"relax_unmapped": True}
    (other,) = [o for o in conflict["outcomes"] if not o["in_force"]]
    assert other["params"] == {"relax_unmapped": False}


def test_the_edit_an_outcome_carries_is_one_the_edit_route_accepts(client_for):
    """The card's radio group has no write of its own: it applies the outcome through `POST /api/pipelines/edit`."""
    c, _ = client_for()
    toml = pipeline("forcefield").to_toml()
    conflict = block(ladder(c, toml), "forcefield")["conflict"]
    (other,) = [o for o in conflict["outcomes"] if not o["in_force"]]
    r = c.post(
        "/api/pipelines/edit", json={"toml": toml, "op": "set", "key": other["method"], "params": other["params"]}
    )
    assert r.status_code == 200, r.text
    assert tomllib.loads(r.json()["toml"])["poses"]["relax_unmapped"] == other["params"]["relax_unmapped"]


def test_without_the_strain_block_there_is_no_conflict_to_state(client_for):
    c, _ = client_for()
    d = ladder(c, pipeline().to_toml())
    assert all(b["conflict"] is None for b in d["blocks"])


# ---------------------------------------------------------------------------------------------- reuse


def test_with_no_baseline_nothing_is_projected_and_the_basis_says_that(client_for):
    """0 of 6 would read as "nothing can be reused". The basis says there is nothing to compare with instead."""
    c, _ = client_for()
    d = ladder(c, pipeline("forcefield").to_toml())
    assert d["reuse"]["blocks"] == 0 and d["reuse"]["of"] == len(d["blocks"])
    assert "no last run to compare with" in d["reuse"]["basis"]
    assert all("no last run to compare with" in b["reuse"]["basis"] for b in d["blocks"])


def test_every_count_from_an_earlier_run_is_labelled_with_where_it_came_from(client_for):
    c, _ = client_for()
    toml = pipeline().to_toml()
    d = ladder(c, toml, baseline_toml=toml)
    assert d["reuse"]["label"] == "last run" and "last run" in d["reuse"]["basis"]
    assert d["reuse"]["blocks"] == d["reuse"]["of"]
    kept = ladder(c, toml, baseline_toml=toml, baseline_from="kept config")
    assert kept["reuse"]["label"] == "kept config" and "kept config" in kept["reuse"]["basis"]


def test_a_changed_knob_makes_that_block_and_everything_below_it_new(client_for):
    c, _ = client_for()
    base = pipeline().to_toml()
    draft = pipeline()
    draft.set("pocket", site=[{"q": 2.0, "atom": 1, "from_atom": 2, "distance": 3.0}])
    d = ladder(c, draft.to_toml(), baseline_toml=base)
    projected = {b["key"]: b["reuse"] for b in d["blocks"]}
    assert projected["paired_poses"]["from_baseline"] is True
    assert (
        projected["pocket"]["from_baseline"] is False and "changed since the last run" in projected["pocket"]["basis"]
    )
    for key in ("parity", "field_interaction", "cut"):
        assert projected[key]["from_baseline"] is False, key
        assert projected[key]["basis"] == "something above it changed since the last run"
    assert d["reuse"]["blocks"] == 1


def test_a_block_the_baseline_never_had_is_new_rather_than_changed(client_for):
    c, _ = client_for()
    d = ladder(c, pipeline("forcefield").to_toml(), baseline_toml=pipeline().to_toml())
    assert block(d, "forcefield")["reuse"]["basis"] == "not in the last run"


# ---------------------------------------------------------------------------------------------- refusals


def test_toml_that_is_not_a_pipeline_is_a_400_on_both_routes(client_for):
    c, _ = client_for()
    for path in ("/api/pipelines/ladder", "/api/pipelines/palette"):
        r = c.post(path, json={"toml": "candidates = 5"})
        assert r.status_code == 400, (path, r.text)


def test_text_that_is_not_toml_is_a_400_naming_the_line(client_for):
    c, _ = client_for()
    r = c.post("/api/pipelines/ladder", json={"toml": "campaign = "})
    assert r.status_code == 400 and "line" in r.json()["reason"].lower()


def test_a_pipeline_with_errors_still_draws_its_ladder_with_the_errors_on_the_blocks(client_for):
    """A draft is edited while it is wrong; a screen that refused to draw one could not be used to fix it."""
    c, _ = client_for()
    cfg = tomllib.loads(pipeline().to_toml())
    cfg["cut"]["keep"] = "many"
    d = ladder(c, dumps(cfg))
    assert [i["message"] for i in block(d, "cut")["issues"] if i["level"] == "error"]
