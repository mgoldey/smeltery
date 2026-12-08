"""Per-SCF reuse (`smeltery.scf_reuse`): an SCF leg identical to one any earlier run computed is not run again.

Engine-free: a stand-in tier drives the checkpoint interface exactly as `FieldInteraction._climb` does (get, else
compute and put), and counts what it computes. `tests/test_stage_reuse.py` drives the real tier on the fake engine.
"""

from __future__ import annotations

import json
import types

import numpy as np
import pytest

from smeltery import reuse, scf_reuse
from smeltery.checkpoint import ScfCheckpoint
from smeltery.model import Candidate, PointCharge, Pose

VERIFIED = {
    "smeltery_source_sha256": "s" * 64,
    "python": "3.12.0",
    "numpy": "2.0.0",
    "ferric": {"version": "0.1.0", "commit": "a" * 40, "dirty": False, "provenance": "VERIFIED from ferric.__build__"},
}


class StubTier:
    """`field_interaction` as the store sees it: a name and its settings."""

    name = "field_interaction"

    def __init__(self, basis: str = "sto-3g") -> None:
        self.basis = basis
        self.field_provenance = {"file": "pocket.pqr", "sha256": "f" * 64}

    def settings(self) -> dict:
        return {"method": "RHF", "basis": self.basis, "energy_conv": 1e-10, "field": self.field_provenance}


def _pose(shift: float) -> Pose:
    return Pose(("O", "H", "H"), np.array([[0.0, 0.0, shift], [0.76, 0.0, 0.5 + shift], [-0.76, 0.0, 0.5 + shift]]))


def _cand(name: str, shift: float, n: int = 2) -> Candidate:
    return Candidate(name, "O", poses=[_pose(shift + 0.1 * i) for i in range(n)])


def _plan(names: dict[str, float], tier=None, field=None):
    return types.SimpleNamespace(
        tier=tier or StubTier(),
        field=field if field is not None else [PointCharge(1.0, (0.0, 0.0, 3.0))],
        candidates=[_cand(n, s) for n, s in names.items()],
    )


@pytest.fixture
def verified(monkeypatch):
    monkeypatch.setattr(reuse, "identity", lambda: dict(VERIFIED))


def _stages(out, store, run_id="run1"):
    st = reuse.RunStages(out, reuse.StageStore(store))
    st.run_id = run_id
    return st


def _view(plan, out, store, checkpoint=None, run_id="run1"):
    return scf_reuse.ScfReuse(
        plan,
        checkpoint,
        _stages(out, store, run_id),
        cacheable=True,
        label_of=lambda c, i: f"{c} pose {i}",
        charge_of=lambda smiles: 0,
    )


def _measure(plan, view) -> list[tuple]:
    """What the tier does for every leg: ask, else compute (a deterministic fake energy) and put. Returns what it
    computed."""
    ran = []
    for c in plan.candidates:
        for i, _pose in enumerate(c.poses):
            for leg in ("vacuum", "field"):
                if view.get(c.name, i, leg, 0) is None:
                    ran.append((c.name, i, leg))
                    energy = -76.0 - 0.01 * i - (0.001 if leg == "field" else 0.0)
                    view.put(
                        {
                            "candidate": c.name,
                            "pose": i,
                            "leg": leg,
                            "converged": True,
                            "iterations": 9,
                            "energy_hartree": energy,
                            "seconds": 1.5,
                            "rung": 0,
                        }
                    )
    return ran


def test_a_new_candidate_reruns_only_its_own_scfs(tmp_path, verified):
    """The active-learning case: the reference is in every batch, and its SCFs run once."""
    store = tmp_path / "store"
    first = _plan({"reference": 0.0, "a": 1.0})
    assert len(_measure(first, _view(first, tmp_path / "it0", store))) == 8

    second = _plan({"reference": 0.0, "b": 2.0})
    view = _view(second, tmp_path / "it1", store, run_id="run2")
    ran = _measure(second, view)
    assert {c for c, _, _ in ran} == {"b"}  # the reference's four SCFs were reused
    s = view.summary()
    assert (s["computed"], s["stored"], s["reused"]) == (4, 4, 4)
    leg = s["legs"][0]
    assert leg["candidate"] == "reference" and leg["reused_from"]["run_id"] == "run1"
    assert leg["reused_from"]["run_dir"] == str(tmp_path / "it0") and leg["reused_from"]["digest"] == leg["digest"]


def test_a_reused_line_is_the_line_first_logged_with_this_runs_candidate(tmp_path, verified):
    store = tmp_path / "store"
    plan = _plan({"x": 0.0})
    _measure(plan, _view(plan, tmp_path / "a", store))
    again = _plan({"x": 0.0})
    row = _view(again, tmp_path / "b", store).get("x", 1, "field", 0)
    assert list(row) == ["candidate", "pose", "leg", "converged", "iterations", "energy_hartree", "seconds", "rung"]
    assert row == {
        "candidate": "x",
        "pose": 1,
        "leg": "field",
        "converged": True,
        "iterations": 9,
        "energy_hartree": -76.0 - 0.01 * 1 - 0.001,
        "seconds": 1.5,
        "rung": 0,
    }


def test_a_killed_run_resubmitted_into_a_new_directory_skips_its_finished_scfs(tmp_path, verified):
    store = tmp_path / "store"
    plan = _plan({"reference": 0.0, "a": 1.0})
    view = _view(plan, tmp_path / "killed", store)

    class Killed(Exception):
        pass

    done = []

    def put_then_die(row, real=view.put):
        real(row)
        done.append(row)
        if len(done) == 3:
            raise Killed

    view.put = put_then_die
    with pytest.raises(Killed):
        _measure(plan, view)

    again = _plan({"reference": 0.0, "a": 1.0})
    ran = _measure(again, _view(again, tmp_path / "resubmitted", store, run_id="run2"))
    assert len(ran) == 8 - 3  # only what the killed run had not finished


@pytest.mark.parametrize(
    "change, vacuum_reused, field_reused",
    [
        ("nothing", True, True),
        ("basis", False, False),
        ("field", True, False),  # a vacuum leg has no field: it is shared across pockets
        ("geometry", False, False),
        ("charge", False, False),
        ("name", False, False),  # the comment line is what the engine is handed, so it is keyed
    ],
)
def test_the_key_is_exactly_what_the_engine_is_handed(tmp_path, verified, change, vacuum_reused, field_reused):
    store = tmp_path / "store"
    plan = _plan({"x": 0.0})
    _measure(plan, _view(plan, tmp_path / "a", store))

    tier = StubTier("6-31g") if change == "basis" else None
    field = [PointCharge(-1.0, (0.0, 0.0, 3.0))] if change == "field" else None
    again = _plan({"y" if change == "name" else "x": 0.0}, tier=tier, field=field)
    if change == "geometry":
        again.candidates[0].poses[0] = _pose(0.0 + 1e-9)
        again.candidates[0].poses[1] = _pose(0.1 + 1e-9)
    view = _view(again, tmp_path / "b", store)
    if change == "charge":
        view._charge = lambda smiles: 1
    name = again.candidates[0].name
    assert (view.get(name, 0, "vacuum") is not None) is vacuum_reused
    assert (view.get(name, 0, "field") is not None) is field_reused


def test_the_fields_provenance_is_not_keyed_its_charges_are(tmp_path, verified):
    store = tmp_path / "store"
    plan = _plan({"x": 0.0})
    _measure(plan, _view(plan, tmp_path / "a", store))
    again = _plan({"x": 0.0})
    again.tier.field_provenance = {"file": "moved/pocket.pqr", "sha256": "f" * 64}
    assert _view(again, tmp_path / "b", store).get("x", 0, "field") is not None


def test_a_different_ferric_build_shares_nothing(tmp_path, monkeypatch):
    store = tmp_path / "store"
    monkeypatch.setattr(reuse, "identity", lambda: dict(VERIFIED))
    plan = _plan({"x": 0.0})
    _measure(plan, _view(plan, tmp_path / "a", store))
    other = {**VERIFIED, "ferric": {**VERIFIED["ferric"], "commit": "b" * 40}}
    monkeypatch.setattr(reuse, "identity", lambda: dict(other))
    again = _plan({"x": 0.0})
    assert len(_measure(again, _view(again, tmp_path / "b", store))) == 4


def test_a_dirty_build_is_never_reused_nor_stored(tmp_path, monkeypatch):
    dirty = {**VERIFIED, "ferric": {**VERIFIED["ferric"], "dirty": True}}
    monkeypatch.setattr(reuse, "identity", lambda: dict(dirty))
    store = tmp_path / "store"
    plan = _plan({"x": 0.0})
    view = _view(plan, tmp_path / "a", store)
    _measure(plan, view)
    assert not list(store.rglob("*.json"))
    s = view.summary()
    assert s["enabled"] is False and "dirty" in s["why_not"] and s["computed"] == 4


def test_a_corrupt_leg_is_set_aside_and_recomputed(tmp_path, verified, capsys):
    store = tmp_path / "store"
    plan = _plan({"x": 0.0})
    _measure(plan, _view(plan, tmp_path / "a", store))
    entry = sorted((store / scf_reuse.SCF_DIR).rglob("*.json"))[0]
    doc = json.loads(entry.read_text())
    doc["output"]["row"]["energy_hartree"] += 1.0  # its sha256 left as it was
    entry.write_text(json.dumps(doc))
    again = _plan({"x": 0.0})
    assert len(_measure(again, _view(again, tmp_path / "b", store))) == 1
    assert "is corrupt" in capsys.readouterr().err


def test_the_runs_own_checkpoint_is_asked_first_and_gets_every_reused_line(tmp_path, verified):
    store, out = tmp_path / "store", tmp_path / "a"
    plan = _plan({"x": 0.0})
    _measure(plan, _view(plan, tmp_path / "first", store))

    out.mkdir()
    cp = ScfCheckpoint(out, "d" * 64, "c" * 64, "primary")
    again = _plan({"x": 0.0})
    view = _view(again, out, store, checkpoint=cp)
    assert _measure(again, view) == []
    assert len(view.reused) == 4
    lines = (out / "calcs.partial.jsonl").read_text().splitlines()
    assert len(lines) == 4  # a reused SCF counts as done in OUT's progress

    # a rerun into the same OUT takes them from its checkpoint, not the store
    cp2 = ScfCheckpoint(out, "d" * 64, "c" * 64, "primary")
    view2 = _view(_plan({"x": 0.0}), out, store, checkpoint=cp2)
    assert _measure(_plan({"x": 0.0}), view2) == [] and view2.reused == []
    assert view2.n_reusable == 4  # the checkpoint's own attributes pass through


def test_only_the_measurement_tiers_take_part(tmp_path, verified):
    plan = _plan({"x": 0.0})
    view = scf_reuse.ScfReuse(plan, None, _stages(tmp_path / "a", tmp_path / "store"))  # StubTier: not smeltery.tiers
    assert view.enabled is False and "leg by leg" in view.why_not
    assert len(_measure(plan, view)) == 4
    assert not list((tmp_path / "store").rglob("*.json"))


def test_without_a_stage_store_there_is_nothing_to_attach(tmp_path):
    plan = _plan({"x": 0.0})
    assert scf_reuse.attach(plan, None, None) is None
    assert scf_reuse.attach(plan, None, reuse.RunStages(tmp_path, None)) is None
