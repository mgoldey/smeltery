"""A block's identity -- (engine, engine version, task, parameters) -- and the cache key that follows from it.

What is checked here, and why each one exists:

* a GUI-only edit does not invalidate a stored stage. The stage key used to hash every `.py` of the package, 239
  files with `bench/` and `gui/` among them, so every release of a UI change emptied every user's store. This holds
  where a trace can record what ran, which is `sys.monitoring`, so Python 3.12 and later. On 3.11, and wherever no
  tool slot is free, `trace()` falls back to the whole package by design: coarser, never stale, and the tests below
  assert that fallback rather than pretending it does not happen.
* a stage computed under one engine build is not served under another, through the sha256 of the binary rather than
  the version string it prints.
* a declared engine that cannot be named refuses reuse, as ferric's build already did.
* a single point, a geometry optimization and a frequency are different blocks of one engine and key apart.
* a result that is not a measurement is kept and never served.
* a store built under the whole-package key is carried over with no recomputation.
* the guard that reads the installed build and refuses the run, including every way the probe can fail.
"""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path

import pytest

from smeltery import code_trace, engines, reuse, scf_reuse

PACKAGE = Path(reuse.__file__).resolve().parent
#: A file no measurement runs or imports: the Bench/GUI edit that used to empty the store.

#: 3.12 and later record what ran; below that every trace is the whole package (`smeltery.code_trace`).
PRECISE = hasattr(sys, "monitoring")

GUI_FILE = PACKAGE / "gui" / "steps.py"

VERIFIED_FERRIC = {"version": "0.1.0rc15", "commit": None, "dirty": False, "provenance": "VERIFIED (index)"}


@pytest.fixture(autouse=True)
def verified_identity(monkeypatch):
    """ferric's build verified, so a refusal in these tests is about the engine under test and nothing else."""
    ident = {"smeltery_source_sha256": reuse.source_digest(), "python": "3", "numpy": "2", "ferric": VERIFIED_FERRIC}
    monkeypatch.setattr(reuse, "identity", lambda: ident)


@pytest.fixture
def fake_xtb(tmp_path, monkeypatch):
    """An `xtb` on PATH whose bytes the test chooses: the engine build is read from the file, not from what it says
    about itself. Returns a function that writes a build and returns its sha256."""
    binaries = tmp_path / "bin"
    binaries.mkdir()
    monkeypatch.setenv("PATH", f"{binaries}{os.pathsep}{os.environ['PATH']}")

    def build(version: str = "6.7.1", filler: str = "") -> str:
        path = binaries / "xtb"
        path.write_text(f"#!/bin/sh\necho 'xtb version {version} (8773734)'\n# {filler}\n")
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
        engines._file_sha.cache_clear()
        engines._probe_version.cache_clear()
        return engines.identity("xtb")["sha256"]

    return build


def _stages(tmp_path, name="store"):
    return reuse.RunStages(None, reuse.StageStore(tmp_path / name))


# ---- the key no longer carries the whole package ------------------------------------------------------------------


def test_a_stage_key_does_not_carry_smeltery_source(tmp_path):
    _key, doc = _stages(tmp_path)._key("field_interaction", "measure", "up", {"basis": "sto-3g"}, ("ferric",), "x")
    assert "smeltery_source_sha256" not in json.dumps(doc["identity"])
    assert doc["code"] == reuse.TRACED  # the entry carries what ran; the key says to check it
    assert doc["task"] == "x" and "ferric" in doc["engines"]


def test_a_gui_only_edit_does_not_invalidate_a_stored_stage(tmp_path):
    """The defect this whole component exists for. The stage key hashed every `.py` in the package, so editing a
    Bench view -- a file no measurement runs or imports -- changed every key and emptied the store."""
    store = reuse.StageStore(tmp_path / "store")
    calls = []

    def compute():
        from smeltery.excited import boltzmann_weights

        calls.append(1)
        return {"energy": boltzmann_weights([0.0], 298.15)[0]}

    args = ("field_interaction", "item", "up", {"basis": "sto-3g"})
    kwargs = {"engine_names": ("ferric",), "task": "single_point"}
    first = reuse.RunStages(None, store).measure_item(*args, compute, **kwargs)
    stored = next(store.all_entries())
    assert stored.code, "an empty manifest would constrain nothing at all"
    if PRECISE:
        assert "gui/steps.py" not in stored.code  # not traced: nothing in the measurement reads it
    else:
        assert "gui/steps.py" in stored.code  # no sys.monitoring: the manifest is the whole package

    before = GUI_FILE.read_bytes()
    try:
        GUI_FILE.write_bytes(before + b"\n# an edit to a Bench view, which no measurement runs\n")
        code_trace._file_sha.cache_clear()
        reuse.source_digest.cache_clear()
        again = reuse.RunStages(None, store).measure_item(*args, compute, **kwargs)
    finally:
        GUI_FILE.write_bytes(before)
        code_trace._file_sha.cache_clear()
        reuse.source_digest.cache_clear()
    assert again == first, "the same computation returned a different answer"
    if PRECISE:
        assert len(calls) == 1, "a GUI edit invalidated a computation it cannot affect"
    else:
        assert len(calls) == 2, "with the whole package as the manifest, any edit recomputes; that is the fallback"


def test_an_edit_to_code_the_stage_ran_does_invalidate_it(tmp_path, monkeypatch):
    """The other half: narrowing the key must not stop it noticing a real change."""
    from smeltery.excited import boltzmann_weights

    store = reuse.StageStore(tmp_path / "store")
    reuse.RunStages(None, store).measure_item(
        "s", "i", "up", {}, lambda: {"w": boltzmann_weights([0.0, 1.0], 298.15)}, ("ferric",), "single_point"
    )
    entry = next(store.all_entries())
    assert "excited.py" in entry.code  # the file that ran, and nothing it did not
    monkeypatch.setattr(code_trace, "matches", lambda m: False)
    assert not reuse.RunStages(None, store).has_item("s", "up", {}, ("ferric",), "single_point")


# ---- the engine's build is the key ---------------------------------------------------------------------------------


def test_a_stage_cached_under_one_engine_build_is_not_served_under_another(tmp_path, fake_xtb):
    """One xtb from conda and one from apt print one version string and are two programs, so the key is the sha256
    of the file. The version string alone could not tell these two apart."""
    store = reuse.StageStore(tmp_path / "store")
    calls = []

    def compute():
        calls.append(1)
        return {"E_gfn2": -1.0}

    args, kwargs = ("gfn2", "pose 0", "up", {"method": "GFN2-xTB"}), {"engine_names": ("xtb",), "task": "single_point"}
    first_sha = fake_xtb(filler="build one")
    reuse.RunStages(None, store).measure_item(*args, compute, **kwargs)
    reuse.RunStages(None, store).measure_item(*args, compute, **kwargs)
    assert len(calls) == 1, "the same build must hit"

    other_sha = fake_xtb(filler="build two, a longer rebuild of the same version")
    assert other_sha != first_sha
    reuse.RunStages(None, store).measure_item(*args, compute, **kwargs)
    assert len(calls) == 2, "another build of the same version was served from the first build's entry"
    assert len({e.key for e in store.all_entries()}) == 2


def test_two_ferric_builds_of_one_pipeline_are_two_keys(tmp_path, monkeypatch):
    """A Python engine keys its entries by the build's commit, not by the release it calls itself.

    This is the half of the question the plan digest does not answer, and deliberately so: the digest says what a
    run was asked to compute, so it is the same under rc13 and rc15, which is why a pipeline resumes across an
    engine upgrade at all. What must not be shared is a *cached result*, because the number itself moved. The key
    carries the build and the digest does not, so the two claims stay apart.

    Asserted on the keys, because two builds of one engine cannot be installed at once. That a changed build
    recomputes rather than reusing is checked above, with two real binaries, for xtb.
    """

    def key_under(commit, version):
        ferric = {**VERIFIED_FERRIC, "version": version, "commit": commit}
        ident = {"smeltery_source_sha256": reuse.source_digest(), "python": "3", "numpy": "2", "ferric": ferric}
        monkeypatch.setattr(reuse, "identity", lambda: ident)
        stages = reuse.RunStages(None, reuse.StageStore(tmp_path / "store"))
        assert stages.base["ferric"]["commit"] == commit, "the key did not read the build it was given"
        return stages.item_key("field_interaction", "up", {"basis": "sto-3g"}, ("ferric",), "single_point")

    rc13 = key_under("6b9d852f" * 5, "0.1.0rc13")
    rc15 = key_under("322c0016" * 5, "0.1.0rc15")
    assert rc13 != rc15, "one key for two ferric builds: the older build's result would be served to the newer"
    assert key_under("6b9d852f" * 5, "0.1.0rc13") == rc13, "the same build must key the same"


def test_an_engine_that_cannot_be_named_refuses_reuse(tmp_path, monkeypatch):
    """ferric's rule, asked of every declared engine: a build nothing can name cannot key a result."""
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))  # no xtb anywhere
    assert "xtb is not installed" in (engines.refusal(("xtb",)) or "")
    assert reuse.refusal({"ferric": VERIFIED_FERRIC}, ("xtb",)) == engines.refusal(("xtb",))
    assert reuse.refusal({"ferric": VERIFIED_FERRIC}, ("ferric",)) is None  # a ferric-only stage is unaffected

    store = reuse.StageStore(tmp_path / "store")
    stages = reuse.RunStages(None, store)
    stages.measure_item("gfn2", "i", "up", {}, lambda: {"v": 1}, ("xtb",), "single_point")
    assert list(store.all_entries()) == []
    (entry,) = [e for e in stages.entries if e["stage"] == "gfn2"]
    assert entry["cacheable"] is False and "xtb is not installed" in entry["why"]


def test_a_binary_is_verified_by_its_bytes_and_not_by_what_it_says(fake_xtb):
    sha = fake_xtb()
    ident = engines.identity("xtb")
    assert ident["sha256"] == sha and ident["version"] == "6.7.1"
    assert ident["provenance"].startswith("VERIFIED: sha256")
    assert "shared libraries" in ident["provenance"], "the limit of a launcher's hash has to be stated"
    assert engines.refusal(("xtb",)) is None
    assert engines.key_identity("xtb") == {"sha256": sha, "version": "6.7.1"}  # no path: two machines agree


# ---- the task axis ---------------------------------------------------------------------------------------------


def test_the_same_engine_asked_for_a_different_task_is_a_different_block(tmp_path):
    """A single point and a geometry optimization of one molecule, by one engine, under one set of parameters, used
    to differ only by the stage name a caller happened to pass."""
    stages = _stages(tmp_path)
    keys = {
        task: stages.item_key("excited_states", "mol", {"preset": "tda-b3lyp-svp"}, ("ferric",), task)
        for task in ("single_point", "geometry_optimization", "frequency")
    }
    assert len(set(keys.values())) == 3


def test_every_cacheable_tier_declares_its_engines_and_its_task():
    """A declaration no test stands behind is a comment: the stages that ARE cached may not lack one."""
    from smeltery.tier_registry import registered_tiers

    for name in reuse.CACHEABLE_TIERS:
        tier = registered_tiers()[name]()
        assert reuse.declared_engines(tier), f"{name} is cached and declares no engine"
        assert reuse.declared_task(tier), f"{name} is cached and declares no task"


def test_every_tier_declares_a_task_in_the_vocabulary():
    from smeltery.tier_registry import registered_tiers

    for name, cls in registered_tiers().items():
        task = reuse.declared_task(cls)  # raises on a typo
        assert task in engines.TASK_KEYS, f"{name} declares no task"


# ---- what is not a measurement is not served -----------------------------------------------------------------------


def test_a_non_converged_leg_is_stored_and_never_served(tmp_path, monkeypatch):
    """`checkpoint.put` runs before the convergence check, so the store took every failed rung and handed it back to
    every later run: one bad afternoon became the permanent answer."""
    store = reuse.StageStore(tmp_path / "store")
    stages = reuse.RunStages(None, store)
    view = _leg_view(stages)
    row = {"candidate": "a", "pose": 0, "leg": "vacuum", "rung": 0, "converged": False, "energy_hartree": -1.0}
    view.put(dict(row))
    assert view.get("a", 0, "vacuum") is None, "a leg that did not converge was served"
    (entry,) = list(scf_reuse.leg_store(store).all_entries())
    assert entry.outcome == "not_converged" and not entry.terminal  # kept, so `cache status` can report it

    view.put({**row, "converged": True, "energy_hartree": -2.0})
    got = view.get("a", 0, "vacuum")
    assert got is not None and got["energy_hartree"] == -2.0


def test_a_timed_out_leg_is_stored_and_never_served(tmp_path):
    store = reuse.StageStore(tmp_path / "store")
    view = _leg_view(reuse.RunStages(None, store))
    row = {"candidate": "a", "pose": 0, "leg": "field", "rung": 0, "converged": False, "outcome": "timeout"}
    view.put(dict(row))
    assert view.get("a", 0, "field") is None
    (entry,) = list(scf_reuse.leg_store(store).all_entries())
    assert entry.outcome == "timeout"


def _leg_view(stages):
    """A `ScfReuse` over one candidate and one pose, with no tier and no run: the key's inputs are the test's."""

    class _Tier:
        name = "field_interaction"
        engines = ("ferric",)
        task = "single_point"

        def settings(self):
            return {"basis": "sto-3g"}

    class _Plan:
        tier = _Tier()
        field = []

        class _C:
            name = "a"
            smiles = "CCO"
            poses = [type("P", (), {"to_xyz": staticmethod(lambda label: f"3\n{label}\nO 0 0 0\n")})()]

        candidates = [_C()]

    return scf_reuse.ScfReuse(_Plan(), None, stages, cacheable=True, label_of=lambda c, p: "x", charge_of=lambda s: 0)


# ---- carrying a store across the change ------------------------------------------------------------------------


def test_a_store_built_under_the_whole_package_key_is_adopted_without_recomputing(tmp_path):
    store = reuse.StageStore(tmp_path / "store")
    stages = reuse.RunStages(None, store)
    old_key, old_doc = stages._whole_package_key("field_interaction", "measure", "up", {"basis": "sto-3g"})
    store.put(old_key, old_doc, "field_interaction", {"per_pose": {"a": {"dE_int": [1.0]}}}, {"run_id": "old"})

    rep = reuse.adopt_stages(store)
    assert rep["stages"] == 1 and rep["legs"] == 0 and not rep["skipped"]
    new_key = stages.stage_key("field_interaction", "measure", "up", {"basis": "sto-3g"}, ("ferric",), "single_point")
    got = store.get_traced(new_key)
    assert got is not None and got.output == {"per_pose": {"a": {"dE_int": [1.0]}}}
    assert got.origin["adopted"]["from"] == old_key and got.origin["adopted"]["code"] == reuse.WHOLE_PACKAGE
    assert reuse.adopt_stages(store)["adopted"] == []  # idempotent


def test_an_entry_made_by_other_code_is_not_adopted(tmp_path):
    store = reuse.StageStore(tmp_path / "store")
    stages = reuse.RunStages(None, store)
    key, doc = stages._whole_package_key("field_interaction", "measure", "up", {})
    doc = {**doc, "identity": {**doc["identity"], "smeltery_source_sha256": "0" * 64}}
    store.put(sha_of(doc), doc, "field_interaction", {"v": 1}, {})
    rep = reuse.adopt_stages(store)
    assert rep["adopted"] == [] and "made by other code" in rep["skipped"][0]["why"]


def sha_of(doc: dict) -> str:
    return reuse.sha(doc)


# ---- the guard -------------------------------------------------------------------------------------------------


def test_the_guard_refuses_what_it_cannot_read_rather_than_passing_it(tmp_path, monkeypatch, fake_xtb):
    """Attacked with stub builds before it was written. Each case below is one of those stubs."""
    fake_xtb(version="6.7.1", filler="a")
    assert engines.check({"xtb": "6.7.1"}) == []
    assert "version 6.6.1 is installed" not in " ".join(engines.check({"xtb": "6.7.1"}))
    assert engines.check({"xtb": "6.6.1"}) == ["xtb is declared as version 6.6.1 but version 6.7.1 is installed"]

    sha = engines.identity("xtb")["sha256"]
    assert engines.check({"xtb": f"sha256:{sha}"}) == []
    assert "the installed sha256 is" in engines.check({"xtb": "sha256:" + "0" * 64})[0]
    assert engines.check({"nosuch": "1"}) == [
        f"nosuch is not an engine smeltery drives; one of {list(engines.known())}"
    ]


def test_a_build_that_names_no_version_is_refused_not_passed(tmp_path, monkeypatch):
    """`tiers.xtb_version` falls back to the WHOLE of stdout+stderr when its regex does not match, so a build that
    prints only "normal termination of xtb" arrives as a 'version'. A pin may not be judged against that."""
    monkeypatch.setattr(
        engines,
        "identity",
        lambda n: {
            "kind": "binary",
            "path": "/x/xtb",
            "binary": "xtb",
            "sha256": "a" * 64,
            "version": "normal termination of xtb",
        },
    )
    (why,) = engines.check({"xtb": "6.7.1"})
    assert "not a version" in why and "normal termination" in why


def test_a_build_that_reports_nothing_is_told_apart_from_one_that_is_absent(monkeypatch):
    monkeypatch.setattr(
        engines,
        "identity",
        lambda n: {"kind": "binary", "path": "/x/xtb", "binary": "xtb", "sha256": "a" * 64, "version": None},
    )
    assert engines.check({"xtb": "6.7.1"}) == [
        "xtb is declared as version 6.7.1 but the installed build reports no version"
    ]
    monkeypatch.setattr(
        engines,
        "identity",
        lambda n: {"kind": "binary", "path": None, "binary": "xtb", "sha256": None, "version": None},
    )
    assert engines.check({"xtb": "6.7.1"}) == ["xtb is declared as 6.7.1 but is not installed (xtb is not on PATH)"]


def test_a_sha_pin_whose_build_cannot_be_read_is_refused(monkeypatch):
    monkeypatch.setattr(
        engines,
        "identity",
        lambda n: {"kind": "binary", "path": "/x/xtb", "binary": "xtb", "sha256": None, "version": "6.7.1"},
    )
    assert engines.check({"xtb": "sha256:" + "a" * 64}) == [
        "xtb is declared as sha256:" + "a" * 64 + " but its sha256 cannot be read"
    ]


def test_enforce_names_every_mismatch_at_once(monkeypatch):
    monkeypatch.setattr(engines, "check", lambda pins: ["one is wrong", "two is wrong"])
    with pytest.raises(engines.EnginePinError, match="one is wrong; two is wrong"):
        engines.enforce({"xtb": "6.7.1", "vina": "1.2.5"})
    engines.enforce(None)
    engines.enforce({})


def test_the_run_refuses_a_pipeline_whose_engine_is_not_installed(tmp_path, monkeypatch, capsys):
    """End to end: `[run] require_engines` and `--require-engine` stop the run before any work."""
    from test_cli import SMALL

    from smeltery.cli import main

    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    cfg = tmp_path / "c.toml"
    cfg.write_text(SMALL.format(floor=0.0) + '\n[run]\nrequire_engines = { xtb = "6.7.1" }\n')
    assert main(["run", str(cfg), "--out", str(tmp_path / "out")]) == 2
    assert "xtb is declared as 6.7.1 but is not installed" in capsys.readouterr().err

    cfg2 = tmp_path / "d.toml"
    cfg2.write_text(SMALL.format(floor=0.0))
    assert main(["run", str(cfg2), "--out", str(tmp_path / "out2"), "--require-engine", "xtb=6.7.1"]) == 2
    assert "is not installed" in capsys.readouterr().err


def test_a_bad_pin_is_a_config_error(tmp_path):
    import tomllib

    from test_cli import SMALL

    from smeltery.config import ConfigError, validate_config

    cfg = tomllib.loads(SMALL.format(floor=0.0) + '\n[run]\nrequire_engines = { nosuch = "1" }\n')
    with pytest.raises(ConfigError, match="which smeltery does not drive"):
        validate_config(cfg)
    cfg = tomllib.loads(SMALL.format(floor=0.0) + "\n[run]\nrequire_engines = 3\n")
    with pytest.raises(ConfigError, match="must be a table"):
        validate_config(cfg)


# ---- the record ------------------------------------------------------------------------------------------------


def test_the_record_carries_every_block_and_every_engine_build():
    from smeltery.docking.provider import VinaProvider
    from smeltery.docking.tier import Docking
    from smeltery.tiers import FieldInteraction, PairedPoses

    blocks, builds = reuse.block_identities([PairedPoses(), Docking(VinaProvider()), FieldInteraction()])
    assert [b["stage"] for b in blocks] == ["paired_poses", "docking", "field_interaction"]
    assert [b["task"] for b in blocks] == ["conformer_search", "docking_search", "single_point"]
    assert set(builds) == {"rdkit", "vina", "meeko", "ferric"}
    assert all("provenance" in v for v in builds.values())


def test_the_catalog_shows_a_block_its_engines_and_its_task():
    from smeltery.methods.catalog import catalog

    assert catalog()["gfn2"].engines == ("xtb",) and catalog()["gfn2"].task == "single_point"
    assert catalog()["field_dft_interaction"].engines == ("ferric",)
    assert catalog()["gfn2"].as_dict()["task"] == "single_point"  # a GUI reading JSON alone sees it too


if sys.platform == "win32":  # pragma: no cover - the fake binary is a shell script
    pytestmark = pytest.mark.skip("the engine-build fixtures write a /bin/sh stub")


def test_a_block_pins_its_own_build_and_the_pin_stays_out_of_the_knobs(tmp_path):
    """`require_engine` in a method's own section: this stage's build, as against `[run] require_engines`, which
    covers every stage that drives that engine. A funnel moves MMFF, Vina, xtb and ferric on their own schedules,
    so one pin for the whole run cannot say what a fork of one stage needs."""
    import tomllib

    from test_cli import SMALL

    from smeltery.config import block_engine_pins, validate_config
    from smeltery.tiers import FieldInteraction

    cfg = tomllib.loads(SMALL.format(floor=0.0) + '\n[field_interaction]\nrequire_engine = "0.1.0rc15"\n')
    validate_config(cfg)
    assert block_engine_pins(cfg) == {"field_interaction": {"ferric": "0.1.0rc15"}}

    # and it is not a knob: the tier is built from the section with the pin taken out, or this raises
    from smeltery.config import _without_pin

    FieldInteraction(**_without_pin(cfg["field_interaction"]))
    assert "require_engine" not in FieldInteraction().settings()


def test_a_blocks_pin_does_not_move_the_digest(tmp_path, monkeypatch):
    """Which build answers is not part of what the run was asked to compute. A hook-bearing method puts its whole
    section into the inputs so its knobs move the digest; the pin is stripped before that, so pinning a build
    cannot invalidate a stored stage or make a pinned reference digest stop matching."""
    from smeltery import planning
    from smeltery.methods import MethodSpec

    class _Poses:  # the simplest hook protocol: a pose source
        def parent_poses(self, cfg, parent, ctx):
            return []

    spec = MethodSpec(
        key="fake",
        label="Fake",
        rung=0,
        role="geometry",
        slot="pose_source",
        section="fake",
        hook=_Poses(),
        order=25,
        file_knobs=(),
    )
    monkeypatch.setattr(planning, "registry", lambda: {"fake": spec})
    monkeypatch.setattr(planning, "active", lambda spec, cfg: True)

    def inputs_for(section):
        extra: dict = {}
        planning._hook_inputs({"fake": section, "_dir": tmp_path}, extra)
        return extra

    pinned = inputs_for({"depth": 3, "require_engine": "0.1.0rc15"})
    bare = inputs_for({"depth": 3})
    assert pinned == bare, "the engine pin reached the inputs, so pinning a build would move the digest"
    assert pinned == {"fake": {"depth": 3}}


def test_two_blocks_cannot_pin_one_engine_to_two_builds(monkeypatch):
    """One machine runs one build, so a pipeline that asks for two is refused before any work rather than at the
    second of the two stages, an hour in."""
    import argparse

    from smeltery import cli
    from smeltery.config import ConfigError

    monkeypatch.setattr(
        "smeltery.config.block_engine_pins",
        lambda cfg: {"pocket_relax": {"xtb": "6.7.1"}, "gfn2": {"xtb": "6.6.0"}},
    )
    with pytest.raises(ConfigError, match="two blocks pin xtb to different builds"):
        cli._enforce_engine_pins({}, argparse.Namespace(require_engine=[]))


def test_a_blocks_pin_wins_over_the_runs_for_the_engine_it_names(monkeypatch):
    """`[run] require_engines` covers every stage that drives the engine; a block that names its own is more
    specific, so it wins for that engine and leaves the rest of the run's pins alone."""
    import argparse

    from smeltery import cli

    seen: dict = {}
    monkeypatch.setattr("smeltery.config.require_engines", lambda cfg: {"xtb": "6.6.0", "vina": "1.2.5"})
    monkeypatch.setattr("smeltery.config.block_engine_pins", lambda cfg: {"gfn2": {"xtb": "6.7.1"}})
    monkeypatch.setattr("smeltery.engines.enforce", lambda pins: seen.update(pins))
    cli._enforce_engine_pins({}, argparse.Namespace(require_engine=[]))
    assert seen == {"xtb": "6.7.1", "vina": "1.2.5"}


def test_the_cache_key_reads_the_run_records_own_build_rather_than_a_second_source():
    """The ownership question the design document leaves open, made harmless whichever way it is settled.

    The cache key and the run record both state a block's engine build, which the component map flags as one fact
    with two owners. They cannot disagree today, and this says why: `key_identity` is a projection of `identity`,
    the same function the record writes, not a second reader of the same registry. So a build that reads one way
    for the record cannot read another way for the key.
    """
    from smeltery import engines

    for name in engines.known():
        ident, key = engines.identity(name), engines.key_identity(name)
        for field, value in key.items():
            assert field in ident, (
                f"key_identity({name!r}) selects {field!r}, which identity() does not return. The key would carry "
                "None for it and stop telling two builds apart, with nothing failing to say so."
            )
            assert value == ident[field], (
                f"key_identity({name!r})[{field!r}] is {value!r} but the record's identity says {ident[field]!r}: "
                "the key and the record would disagree about which build ran."
            )


def test_the_part_of_a_build_a_key_carries_never_includes_where_it_sits():
    """Two machines with the same build must agree, or nothing is ever reused across them.

    `identity` is deliberately machine-specific, since the record should say where a binary was. The key must not
    be, and the only way to keep that true as fields are added is to check it rather than to remember it.
    """
    from smeltery import engines

    for name in engines.known():
        key = engines.key_identity(name)
        assert "path" not in key and "binary" not in key, (
            f"key_identity({name!r}) carries {sorted(key)}, which names where the build sits: two machines with "
            "the same engine would key apart and reuse nothing from each other."
        )
