"""The traced code identity of per-item stage entries (`smeltery.code_trace`, `RunStages.measure_item`), and the
optimized geometry the excited-state tiers share through the stage store (`excited_run.geometry_reuse`)."""

from __future__ import annotations

import sys
import threading
from pathlib import Path

import numpy as np
import pytest

from smeltery import code_trace, excited_run, reuse
from smeltery.cost import available_memory_gb
from smeltery.excited import ExcitedStates, Spectrum, boltzmann_weights
from smeltery.model import Candidate, Pose

#: Python 3.11 has no `sys.monitoring`, so `trace()` returns every source file there (never a partial set): what ran is
#: still in the manifest, but nothing is left out of it.
PRECISE = hasattr(sys, "monitoring")


@pytest.fixture(autouse=True)
def verified_identity(monkeypatch):
    ferric_id = {"version": "0.1.0rc15", "commit": None, "dirty": False, "provenance": "VERIFIED (index)"}
    ident = {"smeltery_source_sha256": "s", "python": "3", "numpy": "2", "ferric": ferric_id}
    monkeypatch.setattr(reuse, "identity", lambda: ident)


def test_a_trace_names_the_files_that_ran_and_what_they_import():
    with code_trace.trace() as ran:
        boltzmann_weights([0.0, 1.0], 298.15)
    m = code_trace.manifest(ran)
    assert "excited.py" in m  # ran
    assert "excited_methods.py" in m and "model.py" in m  # imported by name from excited.py
    assert ("cli.py" in m, "al.py" in m) == (not PRECISE, not PRECISE)  # neither ran nor imported by what ran
    assert code_trace.matches(m)
    assert not code_trace.matches({**m, "excited.py": "0" * 64})


def test_nested_traces_each_see_what_ran_inside_them():
    with code_trace.trace() as outer:
        with code_trace.trace() as inner:
            boltzmann_weights([0.0], 298.15)
        np.zeros(3).sum()  # outside the package: never recorded
    assert inner <= outer
    assert any(f.endswith("excited.py") for f in inner)


def test_two_concurrent_traces_in_one_process_do_not_contaminate_each_other():
    """Temporal runs stage activities concurrently (`asyncio.to_thread`); two open traces used to share one list,
    so each recorded what the other ran and every entry's manifest named code it never touched."""
    ready, done, seen = threading.Barrier(2), threading.Barrier(2), {}

    def run(name, work):
        with code_trace.trace() as ran:
            ready.wait(timeout=30)  # both traces open at once: the contaminating window
            work()
            done.wait(timeout=30)
        seen[name] = {Path(f).name for f in ran}

    threads = [
        threading.Thread(target=run, args=("weights", lambda: boltzmann_weights([0.0, 1.0], 298.15))),
        threading.Thread(target=run, args=("memory", available_memory_gb)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert "excited.py" in seen["weights"] and "cost.py" in seen["memory"]
    if PRECISE:  # without sys.monitoring every trace is the whole package, so there is nothing to keep apart
        assert "cost.py" not in seen["weights"]
        assert "excited.py" not in seen["memory"]


def test_a_thread_with_no_trace_of_its_own_feeds_every_open_trace():
    """A worker pool a traced computation starts must not leave its files out of the manifest: over-recording
    costs a reuse, under-recording serves a stale entry."""
    with code_trace.trace() as ran:
        worker = threading.Thread(target=available_memory_gb)
        worker.start()
        worker.join(timeout=30)
    assert "cost.py" in {Path(f).name for f in ran}


def test_a_second_trace_sees_code_an_earlier_one_already_saw():
    for _ in range(2):
        with code_trace.trace() as ran:
            boltzmann_weights([0.0], 298.15)
        assert any(f.endswith("excited.py") for f in ran)


def test_an_item_is_reused_while_the_code_it_ran_is_unchanged(tmp_path):
    store = reuse.StageStore(tmp_path)
    calls = []

    def compute():
        calls.append(1)
        return {"w": boltzmann_weights([0.0, 1.0], 298.15)}

    first = reuse.RunStages(None, store).measure_item("s", "a", "up", {"k": 1}, compute)
    again = reuse.RunStages(None, store).measure_item("s", "a", "up", {"k": 1}, compute)
    assert first == again and len(calls) == 1
    (entry,) = list(store.entries("s"))
    assert "excited.py" in entry.code and ("cli.py" in entry.code) is not PRECISE


def test_an_item_made_by_other_code_is_kept_but_not_reused(tmp_path):
    store = reuse.StageStore(tmp_path)
    stages = reuse.RunStages(None, store)
    key, doc = stages._item_key("s", "up", {"k": 1})
    store.put(key, doc, "s", {"old": True}, {}, code={"excited.py": "0" * 64})
    assert store.get_traced(key) is None
    assert not stages.has_item("s", "up", {"k": 1})
    got = stages.measure_item("s", "a", "up", {"k": 1}, lambda: {"new": True})
    assert got == {"new": True}
    assert stages.has_item("s", "up", {"k": 1})
    assert len(list(store.entries("s"))) == 2  # the old one is still there, for the code that made it


def test_the_item_key_leaves_smeltery_source_out_and_rdkit_in(tmp_path):
    stages = reuse.RunStages(None, reuse.StageStore(tmp_path))
    _key, doc = stages._item_key("s", "up", {})
    assert "smeltery_source_sha256" not in doc["identity"]
    assert "rdkit" in doc["identity"]
    assert doc["code"] == reuse.TRACED


def test_two_methods_on_one_molecule_share_its_optimized_geometry(tmp_path, monkeypatch):
    optimized = []

    def fake_optimize(self, ferric, pose, charge, label):
        optimized.append(label)
        return Pose(pose.symbols, np.asarray(pose.coords_ang) + 0.01)

    seen = []

    def fake_one(self, ferric, pose, bs, aux, charge, label, cand_name=None):
        seen.append(np.asarray(pose.coords_ang).copy())
        return Spectrum((2.5, 3.0), (0.5, 0.2))

    monkeypatch.setattr(ExcitedStates, "_optimize", fake_optimize)
    monkeypatch.setattr(ExcitedStates, "_one", fake_one)
    store = reuse.StageStore(tmp_path)
    for preset in ("tda-b3lyp-svp", "tda-pbe0-svp"):
        tier = ExcitedStates(preset=preset, n_roots=3, n_conformers=1, seed=7, geometry_optimization="pbe-svp")
        stages = reuse.RunStages(None, store)
        excited_run.molecule_output(tier, Candidate(name="m", smiles="C=CC=O"), None, stages)
        assert tier.geometry_reuse is None  # the hook does not outlive the molecule
    assert len(optimized) == 1
    assert np.array_equal(seen[0], seen[1])
    (geom,) = list(store.entries(excited_run.GEOMETRY_STAGE))
    assert geom.output["cpu_s"] >= 0


def test_without_a_store_every_geometry_is_optimized(monkeypatch):
    optimized = []
    monkeypatch.setattr(
        ExcitedStates,
        "_optimize",
        lambda self, f, p, c, label: optimized.append(label) or Pose(p.symbols, p.coords_ang),
    )
    monkeypatch.setattr(ExcitedStates, "_one", lambda self, *a, **k: Spectrum((2.5,), (0.5,)))
    for _ in range(2):
        tier = ExcitedStates(preset="tda-b3lyp-svp", n_roots=3, n_conformers=1, seed=7, geometry_optimization="pbe-svp")
        excited_run.molecule_output(tier, Candidate(name="m", smiles="C=CC=O"), None)
    assert len(optimized) == 2


def _legacy(store, stages, upstream, output):
    """An entry as the whole-package identity stored it before traced keys (`reuse.RunStages._whole_package_key`)."""
    key, doc = stages._whole_package_key("s", "measure", upstream, {"k": 1})
    store.put(key, doc, "s", output, {"run_id": "old"})
    return key


@pytest.mark.parametrize("same", [True, False])
def test_old_entries_are_adopted_only_after_one_is_recomputed_the_same(tmp_path, same):
    store = reuse.StageStore(tmp_path)
    stages = reuse.RunStages(None, store)
    _legacy(store, stages, "cheap", {"v": 1, "cpu_s": 1.0})
    _legacy(store, stages, "dear", {"v": 2, "cpu_s": 9.0})
    recomputed = []

    def recompute(entry):
        recomputed.append(entry.key_doc["upstream"])
        out = {"v": 1 if same else 5, "cpu_s": 2.0}
        return reuse.RunStages(None, store).measure_item("s", "x", entry.key_doc["upstream"], {"k": 1}, lambda: out)

    rep = reuse.adopt_items(store, "s", {"k": 1}, recompute, lambda a, b: a["v"] == b["v"])
    assert recomputed == ["cheap"]
    assert rep["agrees"] is same
    assert stages.has_item("s", "dear", {"k": 1}) is same
    if same:
        (adopted,) = [e for e in store.entries("s") if e.origin.get("adopted")]
        assert adopted.output == {"v": 2, "cpu_s": 9.0}
        assert adopted.origin["adopted"]["verified_by"] == stages.item_key("s", "cheap", {"k": 1})
    again = reuse.adopt_items(store, "s", {"k": 1}, recompute, lambda a, b: True)
    assert len(recomputed) == (1 if same else 2)  # nothing left to adopt once it has been
    assert again["adopted"] == []
