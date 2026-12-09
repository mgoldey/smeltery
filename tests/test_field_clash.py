"""G10, the field-clash gate: no pose atom inside a pocket point charge.

A point-charge field has no Pauli repulsion, so a pose inside the protein converges to a spurious, hugely
negative dE_int (measured: -211 kcal/mol for six analogues on an unplaced PLB cdk8 parent). Nothing downstream
objects, so the check is measured before any SCF.
"""

from __future__ import annotations

import numpy as np
import pytest

from smeltery import gates, planning
from smeltery.config import ConfigError, StageError, validate_config
from smeltery.methods import registry
from smeltery.model import Candidate, PointCharge, Pose


def _cand(name, xyz_by_pose):
    c = Candidate(name, "C")
    c.poses = [Pose(("C",), np.asarray([xyz], dtype=float)) for xyz in xyz_by_pose]
    return c


FIELD = [PointCharge(-0.5, (0.0, 0.0, 0.0))]


def test_the_default_is_the_librarys_inside_a_charge_line():
    assert gates.MIN_FIELD_DISTANCE_ANG == 1.0  # the library's "inside a charge" line; crystals measure 1.9-2.1
    spec = registry()["field_clash"]
    assert spec.role == "gate" and not spec.implicit  # runs by default, but placeable: a config may tune it
    assert {p.name: p.default for p in spec.params} == {"enabled": True, "min_distance_ang": 1.0, "on_clash": "raise"}


def test_distances_are_per_candidate_per_pose():
    a = _cand("a", [(3.0, 0, 0), (1.0, 0, 0)])
    b = _cand("b", [(2.0, 0, 0), (4.0, 0, 0)])
    d = gates.field_clash_distances([a, b], FIELD)
    assert d == {"a": [3.0, 1.0], "b": [2.0, 4.0]}


def test_a_clash_anywhere_condemns_the_pose_index_everywhere():
    d = {"a": [3.0, 1.0, 3.0], "b": [3.0, 3.0, 0.2]}
    assert gates.clashing_pose_indices(d, 1.5) == [1, 2]
    assert gates.clashing_pose_indices(d, 0.1) == []


def test_misaligned_pose_counts_are_refused_not_guessed():
    with pytest.raises(ValueError, match="not aligned"):
        gates.clashing_pose_indices({"a": [1.0, 2.0], "b": [1.0]}, 1.5)


def _run(cands, cfg_gate):
    results: dict = {}
    summary = planning._check_field_clash({"field_clash": cfg_gate}, cands, FIELD, results)
    return summary, results


def test_raise_names_every_clashing_pose_and_candidate_and_attaches_the_results():
    cands = [_cand("p", [(3.0, 0, 0), (0.5, 0, 0)]), _cand("q", [(3.0, 0, 0), (1.0, 0, 0)])]
    with pytest.raises(StageError, match=r"pose 1: p 0\.50 A, q 1\.00 A") as e:
        _run(cands, {"min_distance_ang": 1.5})
    assert e.value.stage == "field_clash"
    assert e.value.gates["field_clash"]["clashing_pose_indices"] == [1]
    assert len(cands[0].poses) == 2  # raising leaves the candidates as they were


def test_drop_removes_the_index_from_every_candidate_and_per_pose_arrays():
    cands = [_cand("p", [(3.0, 0, 0), (0.5, 0, 0), (4.0, 0, 0)]), _cand("q", [(3, 0, 0), (3, 0, 0), (4, 0, 0)])]
    cands[0].per_pose["docking_score"] = [-7.0, -9.0, -6.0]
    summary, results = _run(cands, {"min_distance_ang": 1.5, "on_clash": "drop"})
    assert [len(c.poses) for c in cands] == [2, 2]
    assert cands[0].per_pose["docking_score"] == [-7.0, -6.0]
    assert results["field_clash"]["clashing_pose_indices"] == [1]
    assert "dropped pose(s) [1]" in summary


def test_dropping_every_pose_is_a_failure_not_an_empty_run():
    cands = [_cand("p", [(0.5, 0, 0), (0.6, 0, 0)])]
    with pytest.raises(StageError, match="nothing is left to drop to"):
        _run(cands, {"min_distance_ang": 1.5, "on_clash": "drop"})


def test_a_clear_run_records_the_distances_it_measured():
    cands = [_cand("p", [(3.0, 0, 0), (4.0, 0, 0)])]
    summary, results = _run(cands, {"min_distance_ang": 1.5})
    assert results["field_clash"]["closest_ang"] == {"p": [3.0, 4.0]}
    assert "all 2 pose(s) clear" in summary


def test_switching_it_off_is_recorded_not_silent():
    cands = [_cand("p", [(0.1, 0, 0)])]
    summary, results = _run(cands, {"enabled": False})
    assert results["field_clash"] == {"enabled": False}
    assert "DISABLED" in summary


@pytest.mark.parametrize(
    "bad,match",
    [
        ({"min_distance_ang": 0}, "positive number"),
        ({"min_distance_ang": True}, "positive number"),
        ({"on_clash": "ignore"}, "'raise' or 'drop'"),
        ({"enabled": "no"}, "true or false"),
        ({"nonsense": 1}, "nonsense"),
    ],
)
def test_the_section_is_validated(bad, match):
    cfg = {
        "campaign": "x",
        "parent": "a",
        "candidates": {"a": "C", "b": "CC"},
        "cut": {"keep": 1, "floor": 4.0},
        "pocket": {"site": [{"q": 1.0, "atom": 0, "from_atom": 1, "distance": 3.0}]},
        "field_clash": bad,
    }
    with pytest.raises(ConfigError, match=match):
        validate_config(cfg)
