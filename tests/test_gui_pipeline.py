"""The GUI helpers: the catalog cannot drift from the CLI or the tier registry, and a pipeline checks its dataflow,
compiles to a config the CLI accepts, and reads every example config back unchanged."""

import json
import re
import tomllib
from pathlib import Path

import pytest

from smeltery import cli
from smeltery.gui import EXECUTION_ORDER, Pipeline, PipelineError, catalog, catalog_json, floor_status, hierarchy
from smeltery.gui._toml import dumps
from smeltery.gui.catalog import RUNGS, params_from_dataclass
from smeltery.tier_registry import registered_tiers
from smeltery.tiers import FieldInteraction, PairedPoses

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = sorted((ROOT / "examples").glob("*.toml"))
CANDS = {"benzoic": "OC(=O)c1ccccc1", "4-F": "OC(=O)c1ccc(F)cc1", "4-Cl": "OC(=O)c1ccc(Cl)cc1"}
SITE = {"q": 1.0, "atom": 0, "from_atom": 1, "distance": 3.0}


def errors(p: Pipeline) -> list[tuple[str | None, str]]:
    return [(i.stage, i.message) for i in p.check() if i.level == "error"]


def runnable() -> Pipeline:
    p = Pipeline.minimal("t", "benzoic", CANDS)
    p.set("pocket", site=[SITE])
    p.set("cut", keep=1, floor=0.0)
    return p


# ---------------------------------------------------------------- one rule about where a block may go


def test_the_palette_offers_exactly_the_blocks_nothing_rules_out():
    """`addable` and the editor's per-place verdict were two expressions of one rule, and the plan names that as one
    of the four facts two components can be wrong about. They now read the same predicate, so the list of blocks
    offered and the sentence said about one cannot drift apart."""
    from smeltery.gui.blocks import why_not_placeable

    p = runnable()
    offered = set(p.addable())
    assert offered, "a runnable pipeline has something to offer"
    for key in catalog():
        why = why_not_placeable(p, key)
        assert (key in offered) == (why is None), (key, why, key in offered)


def test_a_block_the_palette_offers_is_never_refused_for_a_reason_that_is_not_about_the_place():
    """The refusal a reader sees for an offered block names the place, the funnel's order or a missing artefact --
    never that the block is already in the run or cannot run at all, which are the reasons it would not be offered."""
    from smeltery.gui.blocks import fit, places

    p = runnable()
    for key in p.addable():
        for place in places(p):
            verdict = fit(p, key, place)
            if verdict.fits:
                continue
            for reason in ("already in this run", "never placed", "cannot run in a pipeline yet", "cannot share a run"):
                assert reason not in verdict.text, (key, place.id, verdict.text)


def test_a_placed_block_is_refused_everywhere_and_says_the_same_thing_each_time():
    from smeltery.gui.blocks import fit, places

    p = runnable()
    placed = next(k for k in p.keys() if k in catalog())
    assert placed not in p.addable()
    for place in places(p):
        assert fit(p, placed, place).text.endswith("it is already in this run.")


# ---------------------------------------------------------------- catalog


def test_every_registered_tier_is_in_the_hierarchy():
    assert set(registered_tiers()) <= {m.tier for m in catalog().values()}


def test_every_wired_placeable_method_has_an_execution_slot_and_unwired_ones_do_not():
    for k, m in catalog().items():
        assert (k in EXECUTION_ORDER) == m.wired, k


def test_section_knobs_are_the_cli_keys():
    by_key = catalog()
    assert {p.name for p in by_key["structure"].params} == cli.STRUCTURE_KEYS
    assert {p.name for p in by_key["docking"].params} == cli.DOCKING_KEYS
    assert {p.name for p in by_key["cut"].params} == cli.CUT_KEYS
    assert {p.name for p in by_key["pocket"].params} == cli.POCKET_KEYS
    assert {m.gate_key for m in by_key.values() if m.gate_key} == cli.GATE_KEYS
    assert {p.name for m in by_key.values() if m.gate_key for p in m.params} == cli.GATE_OPTION_KEYS
    # tier knobs: a subset of what the CLI lets through, at the tier's own defaults
    for key, cls in (("paired_poses", PairedPoses), ("field_interaction", FieldInteraction)):
        m = by_key[key]
        knobs = {p.name: p.default for p in m.params}
        cli._knobs({m.section: dict.fromkeys(knobs, 0)}, m.section, cls)  # raises on a knob the CLI refuses
        inst = cls()
        assert all(getattr(inst, k) == v for k, v in knobs.items())


def test_a_tier_knob_without_a_widget_is_refused_not_dropped():
    from dataclasses import dataclass, field

    @dataclass
    class T:
        weights: dict = field(default_factory=dict)

    with pytest.raises(TypeError, match="weights"):
        params_from_dataclass(T)


def test_hierarchy_is_ordered_by_rung_and_covers_every_method():
    rungs = hierarchy()
    assert [r.name for r in rungs] == [name for name, _ in RUNGS]
    assert sorted(m.key for r in rungs for m in r.methods) == sorted(catalog())
    assert all(m.wired for r in hierarchy(include_unwired=False) for m in r.methods)


def test_catalog_json_is_plain_json_and_states_what_is_unwired():
    j = json.loads(json.dumps(catalog_json()))
    assert j["methods"]["qmmm"]["wired"] is False and j["methods"]["qmmm"]["why_unwired"]
    assert j["methods"]["field_interaction"]["produces"] == {"dE_int": "kcal/mol"}
    assert "qmmm" not in catalog_json(include_unwired=False)["methods"]


def test_floor_status_agrees_with_the_tier_index_where_it_can_be_derived():
    table = (ROOT / "docs" / "tiers" / "index.md").read_text()
    docs = {m[0]: m[1] for m in re.findall(r"^\| \[(\w+)\]\(\w+\.md\) \| \w+ \| \w+ \| (\S+) \|$", table, re.M)}
    assert docs, "the tier index table did not parse"
    for m in catalog().values():
        status = floor_status(m)
        if m.tier and status != "unknown":
            assert status == docs[m.tier], m.key


# ---------------------------------------------------------------- pipeline


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda p: p.name)
def test_every_example_round_trips_and_checks_clean(path):
    cfg = tomllib.loads(path.read_text())
    p = Pipeline.from_config(cfg)
    assert errors(p) == []
    assert p.to_config() == cfg
    assert tomllib.loads(p.to_toml()) == cfg


def test_minimal_pipeline_reports_every_missing_knob_at_once():
    p = Pipeline.minimal("t", "benzoic", CANDS)
    got = errors(p)
    assert ("cut", "keep is required") in got
    assert any(s == "cut" and "floor" in m for s, m in got)  # FieldInteraction's floor is unmeasured
    p.set("cut", keep=1, floor=0.0)
    assert [s for s, _ in errors(p)] == ["pocket"]  # now the config validator: the pocket has no charges
    p.set("pocket", site=[SITE])
    assert errors(p) == []
    assert p.compile() == {
        "campaign": "t",
        "parent": "benzoic",
        "candidates": CANDS,
        "pocket": {"site": [SITE]},
        "cut": {"keep": 1, "floor": 0.0},
    }


def test_minimal_copies_the_workspace_defaults_its_methods_know_under_nothing_it_sets():
    p = Pipeline.minimal("t", "benzoic", CANDS, defaults={"cut": {"keep": 2, "no_such_knob": 1}, "docking": {"x": 1}})
    assert p.stage("cut").params == {"keep": 2}
    assert "docking" not in p.keys()
    assert Pipeline.minimal("t", "benzoic", CANDS).stage("cut").params == {}


def test_try_from_config_is_none_for_a_config_that_is_not_a_pipeline():
    assert Pipeline.try_from_config({"candidates": "not a table"}) is None
    assert Pipeline.try_from_config(Pipeline.minimal("t", "benzoic", CANDS).to_config()) is not None


def test_compile_refuses_with_every_error():
    p = Pipeline.minimal("t", "benzoic", CANDS)
    with pytest.raises(PipelineError) as e:
        p.compile()
    assert len(e.value.issues) >= 2


def test_dataflow_refuses_a_stage_before_what_it_needs():
    p = runnable()
    p.move("cut", 0)
    assert any(s == "cut" and "dE_int" in m for s, m in errors(p))
    p = runnable()
    p.move("field_interaction", 0)
    msgs = [m for s, m in errors(p) if s == "field_interaction"]
    assert any("poses" in m for m in msgs) and any("field" in m for m in msgs)


def test_order_that_moves_no_data_is_a_note_with_the_real_order():
    """Two stages that read the same artefacts and provide none can be drawn either way round, and the registry
    still decides which runs first. The note says so rather than letting the drawing claim otherwise."""
    p = runnable()
    p.add("pocket_relax")
    p.add("field_clash", at=p.keys().index("pocket_relax"))
    assert errors(p) == []
    notes = [i.message for i in p.check() if i.level == "note" and i.stage is None]
    assert notes and "pocket_relax -> field_clash" in notes[0]


def test_a_reordered_gate_runs_where_it_is_drawn_and_gets_no_note():
    """Gate order is the user's (`[gates] order`), so the drawing is what runs and there is nothing to warn of.

    This used to be the case above: the editor drew the force field first and the note said the run would do
    the opposite, because the runner's gate sequence was written into `planning._run_gates`.
    """
    p = runnable()
    p.add("forcefield")
    p.add("posebusters", at=p.keys().index("forcefield") + 1)
    assert errors(p) == []
    assert [i.message for i in p.check() if i.level == "note" and i.stage is None] == []
    assert p.to_config()["gates"]["order"] == ["forcefield", "posebusters"]
    assert [k for k in Pipeline.from_config(p.to_config()).keys() if k in ("forcefield", "posebusters")] == [
        "forcefield",
        "posebusters",
    ]


def test_the_shipped_gate_order_writes_no_order_key():
    """So a config that never reordered anything keeps the text it had, and its digest with it."""
    p = runnable()
    p.add("posebusters")
    p.add("forcefield")
    assert "order" not in p.to_config()["gates"]


def test_the_force_field_before_posebusters_is_warned_about():
    """It runs, so it is not an error; but a rejected pose is strained, and the record then carries that."""
    p = runnable()
    p.add("forcefield")
    p.add("posebusters", at=p.keys().index("forcefield") + 1)
    warnings = [i.message for i in p.check() if i.level == "warning" and i.stage == "forcefield"]
    assert warnings and "before PoseBusters" in warnings[0]


def test_unwired_tiers_are_shown_but_not_runnable():
    p = runnable()
    p.add("qmmm")
    assert any(s == "qmmm" and "cannot run" in m for s, m in errors(p))
    assert "qmmm" not in runnable().addable()


def test_structure_excludes_pocket_and_needs_docking():
    p = runnable()
    p.add("structure", {"spec": "x.pdb", "center": [0.0, 0.0, 0.0], "pocket_cutoff": 12.0})
    msgs = errors(p)
    assert any("cannot be combined" in m for _, m in msgs)
    assert any(s == "structure" and "docking" in m for s, m in msgs)
    p.remove("pocket")
    p.add("docking")
    assert errors(p) == []
    assert "pocket" not in p.addable()


def test_docking_without_structure_needs_its_own_receptor():
    p = runnable()
    p.add("docking")
    assert any(s == "docking" and "receptor" in m for s, m in errors(p))
    p.set("docking", receptor="r.pdbqt", box_center=[0.0, 0.0, 0.0])
    assert errors(p) == []
    p.set("paired_poses", n_poses=4)  # the CLI refuses n_poses once the parent is docked; the validator says so
    assert [s for s, _ in errors(p)] == ["paired_poses"]


def test_validator_errors_are_attributed_to_their_stage():
    p = runnable()
    p.set("cut", keep=5)
    assert [s for s, _ in errors(p)] == ["cut"]


def test_knob_types_are_checked_before_the_validator():
    p = runnable()
    p.set("field_interaction", max_iter="lots")
    assert errors(p) == [("field_interaction", "max_iter must be an int, got 'lots'")]
    with pytest.raises(KeyError, match="no param"):
        p.set("cut", kept=1)


def test_posebusters_without_relaxed_substituents_is_a_warning():
    p = runnable()
    p.add("posebusters")
    assert any(i.level == "warning" and i.stage == "posebusters" for i in p.check())
    p.set("paired_poses", relax_unmapped=True)
    assert not any(i.level == "warning" for i in p.check())


def test_view_counts_only_the_cut_removing_analogues():
    p = runnable()
    p.add("posebusters")
    rows = {r["stage"]: r for r in p.view()}
    assert list(rows) == ["paired_poses", "pocket", "parity", "posebusters", "field_interaction", "cut"]
    assert rows["parity"]["implicit"] and rows["posebusters"]["candidates_out"] == 3
    assert (rows["cut"]["candidates_in"], rows["cut"]["candidates_out"]) == (2, 1)


def test_add_refuses_implicit_and_duplicate_stages():
    p = runnable()
    with pytest.raises(ValueError, match="always runs"):
        p.add("parity")
    with pytest.raises(ValueError, match="already"):
        p.add("cut")


# ---------------------------------------------------------------- toml


def test_toml_writer_round_trips_config_shapes():
    d = {
        "campaign": 'a "quoted" name',
        "flag": False,
        "n": 3,
        "x": 1e-10,
        "candidates": {"4-F": "F", "with space": "C"},
        "pocket": {"site": [SITE, {**SITE, "q": -1.0}]},
        "box": {"size": [22.0, 16.0, 16.0], "seeds": [7]},
    }
    assert tomllib.loads(dumps(d)) == d


# ---------------------------------------------------------------- phase / rigour / quantity


def test_rung_decomposes_into_a_phase_and_a_rigour():
    """`rung` carried two orderings. Phase is when a stage runs; rigour is how good the physics is,
    and it only means anything between methods measuring the same quantity."""
    from smeltery.gui.catalog import PHASE_INDEX, RIGOUR_INDEX

    for m in catalog().values():
        assert m.phase in PHASE_INDEX, m.key
        assert m.rigour is None or m.rigour in RIGOUR_INDEX, m.key
        # a measurement has a rigour; a prep/refusal/decision does not
        assert (m.rigour is not None) == (m.phase == "score"), m.key


def test_rigour_is_comparable_within_a_quantity_and_not_across_one():
    """The category error the old single ladder could not refuse."""
    by = catalog()
    gfn2, pbe, rhf = by["gfn2"], by["field_dft_interaction"], by["field_interaction"]
    design, esp = by["designability"], by["surface_esp"]

    # same quantity, different rigour: a real ordering
    assert pbe.comparable_rigour(rhf), "RHF and KS-DFT measure the same dE_int at different rigour"
    assert RIGOUR_ORDER(rhf) == RIGOUR_ORDER(pbe), "both are ab-initio rungs of one quantity"

    # GFN2 is NOT a cheaper estimate of that quantity: its tier writes E_gfn2, a total energy, and its measured
    # ordering against DFT carries no information (Spearman 0.011, n=20). The catalog said dE_int anyway, and
    # that label alone put it on the ab-initio ladder; `measures` now names what the tier produces.
    assert gfn2.measures == "E_gfn2" and gfn2.ranks_on is None
    assert not gfn2.comparable_rigour(pbe), "a GFN2 total and a PBE interaction energy are different quantities"
    assert RIGOUR_ORDER(gfn2) < RIGOUR_ORDER(pbe), "it is still the cheaper physics, of something else"

    # different quantities: no ordering exists, whatever their rigour labels say
    assert not pbe.comparable_rigour(design), "an energy and a synthesizability heuristic are not ranked"
    assert not pbe.comparable_rigour(esp), "esp is ab_initio too, and still a different quantity"
    assert not design.comparable_rigour(gfn2), "and the relation is symmetric"


def RIGOUR_ORDER(m):
    from smeltery.gui.catalog import RIGOUR_INDEX

    return RIGOUR_INDEX[m.rigour]


def test_the_three_goal_quantities_are_distinct_and_unranked():
    """A candidate worth synthesising needs affinity AND buildability AND safety. Those are
    different quantities; collapsing them into one order is what lets 'scores better' pass for
    'is better', which is how an unnormalised dE_int rewards added greasy mass."""
    by = catalog()
    affinity = {k for k, m in by.items() if m.measures == "dE_int"}
    assert {"field_interaction", "field_dft_interaction"} <= affinity
    # and GFN2 is not in it: it measures its own total energy and ranks on nothing, which is why a cut cannot
    # be configured against it and why it never joins the ab-initio ladder.
    assert "gfn2" not in affinity and by["gfn2"].ranks_on is None
    assert by["designability"].measures == "designability"
    assert by["designability"].measures not in {by[k].measures for k in affinity}
    for k in affinity:
        assert not by[k].comparable_rigour(by["designability"])


def test_rung_is_still_a_faithful_view_of_the_decomposition():
    """`rung` stays, derived, so nothing that reads it breaks."""
    from smeltery.gui.catalog import _RUNG_FROM

    for m in catalog().values():
        assert _RUNG_FROM[(m.phase, m.rigour)] == m.rung, m.key


def test_an_optional_stage_with_default_knobs_survives_the_round_trip():
    """Adding a stage without setting any knob is a decision. It used to vanish on to_config -> from_config, because
    empty sections were not written, so a GUI holding the pipeline as TOML could not add one."""
    p = Pipeline.minimal("t", "benzoic", {"benzoic": "OC(=O)c1ccccc1", "4-F": "OC(=O)c1ccc(F)cc1"})
    p.add("docking")
    assert "docking" in Pipeline.from_config(p.to_config()).keys()
    assert "docking" in Pipeline.from_toml(_toml_dumps(p.to_config())).keys()


def _toml_dumps(cfg):
    from smeltery.gui._toml import dumps

    return dumps(cfg)


# ---- RHF or KS-DFT: one measurement, either tier -------------------------------------------------------------


def _pbe() -> Pipeline:
    p = runnable()
    p.remove("field_interaction")
    p.add("field_dft_interaction", {"functional": "PBE"})
    return p


def test_removing_rhf_asks_for_rhf_or_ks_dft_and_offers_ks_dft():
    p = runnable()
    assert "field_dft_interaction" not in p.addable(), "an alternative is not offered while RHF is placed"
    p.remove("field_interaction")
    (msg,) = [m for s, m in errors(p) if s is None and "every pipeline needs it" in m]
    assert "'field_interaction'" in msg and "'field_dft_interaction'" in msg
    assert "field_dft_interaction" in p.addable()


def test_a_ks_dft_pipeline_is_runnable_and_compiles_to_the_cli_section():
    p = _pbe()
    assert errors(p) == []
    cfg = p.compile()
    assert cfg["field_dft_interaction"] == {"functional": "PBE"} and "field_interaction" not in cfg
    assert type(cli.build_plan(cli.validate_config(cfg)).tier).__name__ == "FieldDftInteraction"


def test_a_ks_dft_config_reads_back_as_ks_dft_only_and_round_trips():
    """The required RHF stage must not be re-added beside its alternative when the config is read."""
    text = _pbe().to_toml()
    back = Pipeline.from_toml(text)
    assert "field_dft_interaction" in back.keys() and "field_interaction" not in back.keys()
    assert back.to_toml() == text
    # a config with neither section still reads as RHF, as `smeltery run` would run it
    plain = Pipeline.from_toml(runnable().to_toml())
    assert "field_interaction" in plain.keys() and "field_dft_interaction" not in plain.keys()


def test_rhf_and_ks_dft_together_is_refused_whichever_was_placed_first():
    for first, second in (
        ("field_interaction", "field_dft_interaction"),
        ("field_dft_interaction", "field_interaction"),
    ):
        p = runnable()
        if first == "field_dft_interaction":
            p.remove("field_interaction")
            p.add(first)
        p.add(second)
        assert any("cannot be combined" in m for _, m in errors(p)), (first, second)


def test_an_empty_ks_dft_stage_survives_the_toml_round_trip():
    """Placing the alternative is the decision even with default knobs; dropping its empty section would silently
    turn the pipeline back into RHF."""
    p = runnable()
    p.remove("field_interaction")
    p.add("field_dft_interaction")
    back = Pipeline.from_toml(p.to_toml())
    assert "field_dft_interaction" in back.keys() and "field_interaction" not in back.keys()


# ---------------------------------------------------------------- every setting explained, defaults copied in


def test_every_wired_param_has_help():
    bare = [f"{k}.{p.name}" for k, m in catalog().items() if m.wired for p in m.params if not p.help.strip()]
    assert bare == []


def test_add_copies_the_workspace_default_into_the_stage():
    p = runnable()
    p.remove("field_interaction")
    s = p.add("field_dft_interaction", defaults={"field_dft_interaction": {"basis": "def2-svp"}, "cut": {"z": 3.0}})
    assert s.params == {"basis": "def2-svp"}
    assert 'basis = "def2-svp"' in p.to_toml().replace("'", '"')


def test_an_explicit_param_beats_the_default_and_unknown_names_are_not_copied():
    p = runnable()
    p.remove("field_interaction")
    s = p.add(
        "field_dft_interaction",
        {"basis": "sto-3g"},
        defaults={"field_dft_interaction": {"basis": "def2-svp", "functional": "PBE0", "gone": 1}},
    )
    assert s.params == {"basis": "sto-3g", "functional": "PBE0"}


def test_a_default_is_copied_not_referenced(tmp_path):
    """Deleting the workspace's defaults afterwards changes nothing: the config alone fixes the run."""
    from smeltery.cli import build_plan, load_config
    from smeltery.record import RunRecord

    store = tmp_path / "methods.toml"
    store.write_text('[field_dft_interaction]\nbasis = "def2-svp"\n')
    defaults = tomllib.loads(store.read_text())
    p = runnable()
    p.remove("field_interaction")
    p.add("field_dft_interaction", defaults=defaults)
    p.set("cut", floor=0.0)
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text(p.to_toml())
    assert 'basis = "def2-svp"' in cfg_path.read_text()

    def digest() -> str:
        plan = build_plan(load_config(cfg_path))
        return RunRecord(plan.cfg["campaign"], plan.inputs, plan.tiers, {}).input_digest

    before = digest()
    store.unlink()
    assert digest() == before


def test_the_cost_and_memory_text_is_read_from_the_code_that_owns_the_numbers(monkeypatch):
    """Changing a calibration value changes the catalog string: the text cannot drift from the model."""
    import dataclasses

    from smeltery import cost
    from smeltery.gui.catalog import cost_model, memory_model

    cal = cost.rhf_calibration()
    assert f"{cal.reference_nbf} bf" in cost_model("field_interaction")
    assert f"{cal.reference_seconds:.3g} s per pose" in cost_model("field_interaction")
    changed = dataclasses.replace(cal, reference_nbf=777, reference_seconds=123.0, exponent=1.5, basis="def2-svp")
    monkeypatch.setattr(cost, "rhf_calibration", lambda: changed)
    text = cost_model("field_interaction")
    assert "777 bf" in text and "123 s per pose" in text and "^1.50" in text and "DEF2-SVP only" in text

    assert f"{cost.PBE_REFERENCE_VACUUM_SECONDS:g} s vacuum" in cost_model("field_dft_interaction")
    monkeypatch.setattr(cost, "PBE_REFERENCE_VACUUM_SECONDS", 12.5)
    monkeypatch.setattr(cost, "PBE_REFERENCE", cost.DftSize(n_atoms=9, n_basis_functions=33))
    dft = cost_model("field_dft_interaction")
    assert "12.5 s vacuum" in dft and "9 atoms, 33 bf" in dft

    from smeltery.tiers import FieldDftInteraction

    # the budget is the tier's own default, read from an instance rather than written into the text
    assert f"default {FieldDftInteraction().memory_budget_gb:g}" in memory_model("field_dft_interaction")


def test_a_method_without_a_model_says_it_cannot_say():
    from smeltery.gui.catalog import cost_model, memory_model

    assert cost_model("structure").startswith("cannot say") and memory_model("cut").startswith("cannot say")


def test_a_blocks_identity_comes_from_the_catalog_not_a_table_of_the_screens_own():
    """`gui.blocks` carried its own engine table, which was a second answer and wrong in two places.

    It named AutoDock Vina for docking, whose engine follows from the provider a run was built with, and smeltery
    for every block whose tier declares nothing. Both now read from the block itself.
    """
    from smeltery.gui.blocks import identity
    from smeltery.methods.catalog import catalog

    assert not hasattr(__import__("smeltery.gui.blocks", fromlist=["x"]), "ENGINES")

    docking = identity("docking")
    assert docking.engine == "none declared" and "provider" in docking.engine_note

    # Every block answers now, where eleven of them reported nothing before.
    for key, m in catalog().items():
        ident = identity(key)
        assert ident.task, key
        if m.engines:
            assert ident.engine == ", ".join(m.engines), key
        else:
            # No engine to name, so the block says why: smeltery's own arithmetic, a package the engine registry
            # does not key, or an engine the provider decides.
            assert ident.engine == "none declared", key
            assert ident.engine_note, key


def test_a_block_says_what_it_does_to_the_geometry_it_is_handed():
    """Three blocks treat a paired core three ways, and nothing said so until now.

    An analogue's pose is paired to its parent's by copying the common core exactly, so pose noise cancels in a
    difference; whether a later block keeps that core fixed decides whether the cancellation survives it. The
    answers below are each read from the block's own code, not inferred from its role.
    """
    from smeltery.gui.blocks import geometry_words
    from smeltery.methods.catalog import catalog

    c = catalog()
    # Relaxes the substituent with every mapped atom fixed, and copies the mapped coordinates back.
    assert c["paired_poses"].geometry == "holds_core"
    # Relaxes each pose in place against the pocket wall, holding the core, returned bit for bit.
    assert c["pocket_relax"].geometry == "holds_core"
    # Minimizes a PRIVATE COPY for the strain number: the pose the later stages measure is untouched.
    assert c["forcefield"].geometry == "reads"
    # One shared rigid motion, so no atom moves relative to another and a paired core stays paired.
    assert c["given_poses"].geometry == "rigid" and c["bound_pose"].geometry == "rigid"
    # Which engine docking drives follows from its provider, so what it does to a geometry is not fixed here.
    assert c["docking"].geometry is None

    assert "holding the parent-mapped core fixed" in geometry_words(c["pocket_relax"])
    assert geometry_words(c["docking"]) == "", "unstated is shown as unstated, never as changing nothing"


def test_an_unknown_geometry_stance_is_refused_rather_than_carried():
    """A typo must not become a fourth stance: a wrong word here reads as a promise that a core is safe."""
    import pytest

    from smeltery.methods import MethodSpec

    with pytest.raises(ValueError, match="unknown geometry"):
        MethodSpec("x", "X", "check", "gate", geometry="holds-core")


def test_a_block_whose_engine_is_absent_says_so_and_stays_in_the_palette():
    """A pipeline is a document; whether it runs on this machine is a different question.

    So a block whose engine is missing is still listed and still addable, with a line saying what is missing.
    Hiding it would answer "where did that block go?" with silence.
    """
    from smeltery.gui.blocks import unavailable_here
    from smeltery.methods.catalog import catalog

    c = catalog()
    # A block that declares no engine can never be unavailable: it is smeltery's own arithmetic, or the engine
    # follows a provider this screen cannot know.
    assert unavailable_here(c["cut"]) == "" and unavailable_here(c["docking"]) == ""
    # One that does declare an engine answers from the same reader the run record uses.
    gfn2 = unavailable_here(c["gfn2"])
    assert gfn2 == "" or ("xtb" in gfn2 and "not available here" in gfn2)


def test_availability_is_a_narrower_question_than_whether_a_build_can_be_named():
    """`engines.refusal` turns down a build it cannot NAME, including a dirty one that runs perfectly well.

    A palette must not grey such a block: it can run, it simply could not key a cached result. So availability asks
    only whether the engine is present, and the two helpers are kept apart on purpose.
    """
    from smeltery import engines

    # rdkit is a dependency, so it is present wherever the tests run.
    assert engines.installed("rdkit") is None
    assert engines.unavailable(("rdkit",)) is None
    # An engine that is absent names what is missing rather than saying "unavailable".
    missing = [n for n in engines.known() if engines.installed(n)]
    for name in missing:
        why = engines.installed(name)
        assert "not on PATH" in why or "is not installed" in why, (name, why)
