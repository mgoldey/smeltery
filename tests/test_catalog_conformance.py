"""Catalog conformance: every declaration in the method catalog matches the thing it declares.

A declaration no test stands behind is a comment. Each defect this module would have caught reached a written
plan because a declaration and the code disagreed and nothing compared them:

* `gfn2` and `forcefield` declared the same quantity and unit as the ab-initio field tiers (`dE_int`), while
  their own tiers write `E_gfn2` and `E_mmff` -- total energies, and gates rather than rankers. The rigour
  ladder read GFN2 as a cheaper estimate of the same number as PBE.
* `docking` declared `docking_score`, which no tier produces; `Docking.QUANTITY` is `dock_score`.
* Four shipped tiers declared no `is_delta_g` at all, and the guard that refuses to difference a rank-only
  score defaulted a missing declaration to True, so it never fired for any of them.

What is asserted here, for every WIRED method: the quantity it says it measures is one its tier produces; a
measuring tier says whether its quantities are free energies; a floor that is not None names the settings it was
measured at; `ranks_on` is one of the method's own `provides` and is set exactly for the methods a cut consumes;
and the sequence `build_plan` actually runs its stages in agrees with `execution_order()`.

Unwired methods are left out on purpose: nothing runs them, and `surface_esp`, `qmmm` and `designability` carry
exactly this kind of mismatch today (`esp`, `dE_int` and `designability` are produced by none of their tiers).
Wiring one makes it a wired method, and this module then refuses it until its declaration is honest.
"""

from __future__ import annotations

import tomllib

import pytest

from smeltery.config import StageError, validate_config
from smeltery.methods import execution_order, registry
from smeltery.methods.catalog import catalog, method
from smeltery.tier_registry import registered_tiers

#: The artefacts a downstream cut ranks on (`cut.needs`, plus the excited-state pipeline's own, which
#: `smeltery.gui.pipeline.Pipeline.check` substitutes when `[excited_states]` is placed).
RANKABLE = {"dE_int", "target_offset_nm"}


def wired() -> dict:
    return {k: m for k, m in catalog().items() if m.wired}


def tier_instance(key: str):
    """The method's tier at its own defaults, or None when a tier cannot be built without run-time inputs."""
    tier = catalog()[key].tier
    if tier is None:
        return None
    try:
        return registered_tiers()[tier]()
    except Exception:
        return None


# ------------------------------------------------------------------ what a method says it measures


@pytest.mark.parametrize("key", sorted(k for k, m in wired().items() if m.tier is not None))
def test_a_wired_method_measures_a_quantity_its_tier_produces(key):
    m = catalog()[key]
    tier = tier_instance(key)
    if tier is None:  # needs constructor inputs: the class attribute is all a catalog can be checked against
        declared = getattr(registered_tiers()[m.tier], "QUANTITY", None)
        assert m.measures is None or declared is None or m.measures == declared, (
            f"{key} declares measures={m.measures!r} but its tier's own QUANTITY is {declared!r}"
        )
        return
    produces = tier.produces()
    if not produces:  # a pose builder: it writes no per_pose quantity, so it may claim none
        assert m.measures is None, f"{key} declares measures={m.measures!r} but tier {m.tier!r} produces nothing"
        return
    assert m.measures in produces, (
        f"{key} declares measures={m.measures!r}, which tier {m.tier!r} does not produce "
        f"({sorted(produces)}). The catalog may not claim a quantity the code does not compute."
    )


@pytest.mark.parametrize("key", sorted(wired()))
def test_ranks_on_names_an_artefact_the_method_provides(key):
    m = catalog()[key]
    if m.ranks_on is None:
        assert not (set(m.provides) & RANKABLE), (
            f"{key} provides {sorted(set(m.provides) & RANKABLE)}, which a cut ranks on, but declares ranks_on=None"
        )
        return
    assert m.ranks_on in m.provides, f"{key} ranks on {m.ranks_on!r}, which it does not provide ({list(m.provides)})"
    assert m.ranks_on in RANKABLE, f"{key} ranks on {m.ranks_on!r}, which no cut consumes"


def test_the_gates_measure_honestly_and_rank_on_nothing():
    """The live defect, as an assertion: GFN2 and MMFF94 are not cheaper estimates of the ab-initio dE_int."""
    cat = catalog()
    for key in ("gfn2", "forcefield"):
        assert cat[key].ranks_on is None and cat[key].rank_evidence
        assert cat[key].measures != cat["field_interaction"].measures
        assert not cat[key].comparable_rigour(cat["field_dft_interaction"])
    assert cat["field_interaction"].comparable_rigour(cat["field_dft_interaction"])


# ------------------------------------------------------------------ what a tier says about its numbers


@pytest.mark.parametrize("key", sorted(k for k, m in wired().items() if m.tier is not None))
def test_a_wired_method_s_tier_declares_whether_its_quantities_are_free_energies(key):
    cls = registered_tiers()[catalog()[key].tier]
    flag = getattr(cls, "is_delta_g", None)
    assert isinstance(flag, bool) or isinstance(flag, property), (
        f"tier {catalog()[key].tier!r} has no is_delta_g. funnel.paired_delta reads a missing declaration as a "
        "refusal, so an undeclared tier cannot be differenced at all; declare it."
    )


@pytest.mark.parametrize("key", sorted(k for k, m in wired().items() if m.tier is not None))
def test_a_floor_that_is_not_none_names_the_settings_it_was_measured_at(key):
    tier = tier_instance(key)
    if tier is None:
        return
    at = getattr(tier, "floors_measured_at", {})
    for quantity in tier.produces():
        if tier.systematic_floor(quantity) is not None:
            assert quantity in at, (
                f"tier {tier.name!r} reports a floor for {quantity!r} without saying at which method, functional "
                "and basis it was measured; a floor measured at one basis answers for no other"
            )


def test_a_floor_does_not_answer_for_settings_it_was_not_measured_at():
    """The mechanism bites: change the method a floor was measured at and the floor goes away."""
    import dataclasses

    from smeltery.tiers import Gfn2

    tier = Gfn2()
    assert tier.systematic_floor("E_gfn2") == pytest.approx(0.825)
    at = tier.floors_measured_at["E_gfn2"]
    assert at.matches(tier.settings())
    assert not dataclasses.replace(at, method="GFN1-xTB").matches(tier.settings())
    assert not dataclasses.replace(at, basis="sto-3g").matches(tier.settings())  # xtb has no basis to match


def test_a_floor_is_asked_for_at_the_pipeline_s_own_knobs():
    """`tier_floor_at` is what a caller holding a stage's knobs needs: it never builds the tier with none.

    `smeltery.gui.pipeline.Pipeline._tier_floor` instantiates the measurement tier with no knobs, so a floor is
    checked against settings nobody configured; it is one line away from asking this instead.
    """
    from smeltery.methods.catalog import tier_floor_at

    assert tier_floor_at("gfn2", {}, "E_gfn2") == pytest.approx(0.825)
    assert tier_floor_at("gfn2", {}, "dE_int") is None  # not a quantity it produces
    assert tier_floor_at("field_interaction", {"basis": "def2-svp"}, "dE_int") is None  # unmeasured at any basis
    assert tier_floor_at("field_interaction", {"nonsense": 1}, "dE_int") is None  # knobs the tier does not take
    assert tier_floor_at("cut", {}, "dE_int") is None  # no tier at all


def test_paired_delta_refuses_a_tier_that_has_not_declared_itself():
    from smeltery import Candidate, IncomparableError, paired_delta

    class Undeclared:  # the shape four shipped tiers had: everything but the declaration
        name = "undeclared"

        def produces(self):
            return {"q": "kcal/mol"}

        def systematic_floor(self, quantity):
            return 0.1

    parent, analogue = Candidate("p", "CCO"), Candidate("a", "CCCO")
    parent.per_pose["q"], analogue.per_pose["q"] = [1.0, 2.0], [2.0, 3.0]
    with pytest.raises(IncomparableError, match="has not declared"):
        paired_delta(parent, analogue, "q", Undeclared())


# ------------------------------------------------------------------ knob bounds


def test_the_cut_s_knobs_carry_the_bounds_that_let_it_refuse_to_rank():
    """A cut with a negative floor or a vanishing z resolves every pair, so it can never answer UNRANKED."""
    cut = method("cut")
    assert cut.param("floor").min == 0.0 and cut.param("floor").unit == "kcal/mol"
    assert cut.param("z").min == 0.5
    assert cut.param("min_pairs").min == 2
    assert cut.param("floor").check(-5.0) and cut.param("z").check(0.0) and cut.param("min_pairs").check(1)
    assert cut.param("floor").check(0.0) is None  # a pipeline that ranks today still ranks


def test_a_param_cannot_declare_a_bound_its_own_default_breaks():
    from smeltery.methods.catalog import Param

    with pytest.raises(ValueError, match="default is out of bounds"):
        Param("z", "float", 0.1, min=0.5)
    with pytest.raises(ValueError, match="kind 'int' or 'float'"):
        Param("who", "str", min=1)


# ------------------------------------------------------------------ the order stages run in

CONFIG = """
campaign = "conformance"
parent = "ethanol"

[candidates]
ethanol = "CCO"
propanol = "CCCO"

[poses]
n_poses = 2

[[pocket.site]]
q = 1.0
atom = 2
from_atom = 1
distance = 3.0

[field_clash]
enabled = false

[cut]
keep = 1
floor = 0.0
"""

#: Stage names `smeltery.planning` passes to `_stage` that are not the method's key (its section instead).
_STAGE_KEY = {(s.section or s.key): s.key for s in registry().values()}


def stage_sequence(extra: str = "") -> list[str]:
    """The method keys `build_plan` calls `_stage` for, in order, on a config that needs no optional extra.

    A stage whose own dependency is missing from this environment still records its name before it fails, so
    the sequence is the sequence `build_plan` asked for either way.
    """
    from smeltery import planning

    seq: list[str] = []
    real = planning._stage

    def spy(name, fn, log=None):
        seq.append(_STAGE_KEY.get(name, name))
        return real(name, fn, log)

    planning._stage = spy
    try:
        planning.build_plan(validate_config(tomllib.loads(CONFIG + extra)))
    except StageError:
        pass  # an optional extra is not installed; the names up to it are still what build_plan called
    finally:
        planning._stage = real
    return seq


def test_build_plan_runs_the_stages_it_runs_in_execution_order():
    """The relative order of the stages a run actually reaches equals the registry's declared order."""
    seq = stage_sequence("[gates]\nforcefield = true\n")
    assert seq, "build_plan called no stage"
    assert set(seq) <= set(execution_order()), f"{sorted(set(seq) - set(execution_order()))} are not registered"
    assert seq == [k for k in execution_order() if k in seq], (
        f"build_plan ran {seq}, while execution_order() puts those stages in "
        f"{[k for k in execution_order() if k in seq]}"
    )


@pytest.mark.xfail(
    strict=True,
    reason="C6: pocket_relax is declared at order 45, before parity at 50, and build_plan calls parity first. "
    "Two declarations of one fact, and they disagree; build_plan is the order component's to change, not this "
    "one's. Remove this marker with that fix.",
)
def test_pocket_relax_runs_where_the_registry_says_it_does():
    seq = stage_sequence("[pocket_relax]\nwall_ang = 1.0\n")
    assert "pocket_relax" in seq
    assert seq == [k for k in execution_order() if k in seq]
