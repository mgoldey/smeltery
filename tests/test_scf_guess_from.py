"""`FieldInteraction.guess_from`: start an SCF from a converged density (`run_rhf(dm0=...)`).

Every SCF of a field tier is a fresh MINAO guess by default, which throws away a solution that is
already close to the next one. Two reuses are available, both at FIXED atoms:

* `"leg"`  the field leg starts from the vacuum leg's density -- the SAME geometry and AOs, only the
           one-electron potential differs.
* `"pose"` additionally each pose starts from the previous pose's vacuum density. Sound only because
           `[given_poses]` poses are RIGID motions of one conformer (ferric's `warm_start` notes the
           occupied metric is exactly 1 under rigid translation/rotation).

These tests use a FAKE engine, so they assert the plumbing -- which density reaches which call, and
that nothing is passed when reuse is off -- not the speed-up, which belongs to a benchmark.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest import mock

import numpy as np
import pytest

from smeltery import Candidate, PointCharge, Pose
from smeltery.tiers import GUESS_FROM, FieldInteraction, _density_of


class _Engine:
    """A ferric stand-in that records every `run_rhf` call and hands back a per-call density.

    `FieldInteraction.run` does `import ferric`, so `_run` installs this in `sys.modules`.
    """

    def __init__(self, *, with_density: bool = True, nao: int = 4) -> None:
        self.calls: list[dict] = []
        self.with_density, self.nao, self._n = with_density, nao, 0
        self.Molecule = SimpleNamespace(from_xyz_string=lambda xyz, charge=0: SimpleNamespace(xyz=xyz))
        self.BasisSet = SimpleNamespace(bundled=lambda name: SimpleNamespace(name=name))

    def run_rhf(self, mol, bs, **kw):
        self._n += 1
        self.calls.append({"leg": "field" if kw.get("point_charges") else "vacuum", "dm0": kw.get("dm0")})
        dm = np.full((self.nao, self.nao), float(self._n))
        res = {"converged": True, "iterations": 3, "energy": -1.0 * self._n}
        if self.with_density:
            return SimpleNamespace(**res, density=lambda dm=dm: dm)
        return SimpleNamespace(**res)


def _run(reuse: str, *, n_poses: int = 3, with_density: bool = True) -> _Engine:
    eng = _Engine(with_density=with_density)
    sym = ("O", "H", "H")
    cand = Candidate("c", "O")
    cand.poses = [Pose(sym, np.array([[0.0, 0, 0], [0.96, 0, 0], [-0.3, 0.9, 0]]) + i) for i in range(n_poses)]
    tier = FieldInteraction(basis="sto-3g", guess_from=reuse)
    with mock.patch.dict(sys.modules, {"ferric": eng}):
        tier.run([cand], {"field": [PointCharge(1.0, (5.0, 0.0, 0.0))]})
    return eng


def test_off_is_the_historical_behaviour_and_passes_no_density():
    eng = _run("off")
    assert len(eng.calls) == 6, "3 poses x (vacuum + field)"
    assert all(c["dm0"] is None for c in eng.calls), "guess_from='off' must not change any call"


def test_leg_starts_the_field_leg_from_the_vacuum_leg_of_the_same_pose():
    eng = _run("leg")
    vac = [c for c in eng.calls if c["leg"] == "vacuum"]
    fld = [c for c in eng.calls if c["leg"] == "field"]
    assert all(c["dm0"] is None for c in vac), "a vacuum leg has nothing earlier at its own geometry"
    assert all(c["dm0"] is not None for c in fld), "every field leg should start from its vacuum leg"
    # The density handed to field pose i is the one its OWN vacuum leg returned, not an earlier pose's.
    for i, c in enumerate(fld):
        assert c["dm0"][0][0] == pytest.approx(2.0 * i + 1), f"field pose {i} got the wrong density"


def test_pose_is_refused_up_front_because_a_rigid_motion_moves_the_basis():
    """Measured against ferric rc12, not assumed: `tr(D S)` came to 9.93 of 10 electrons on a 20 degree
    rotation and 63.42 of 64 on a 15 degree one, and ferric raised. The AO basis moves with the atoms, so a
    carried density is not idempotent in the new overlap; only the Löwdin re-orthonormalization inside
    ferric's `warm_start` fixes that, and `run_rhf(dm0=...)` does not do it. Refused in `__post_init__` so a
    long run cannot die part-way through.
    """
    with pytest.raises(ValueError, match="rigid motion"):
        FieldInteraction(basis="sto-3g", guess_from="pose")


def test_reuse_is_skipped_when_the_engine_cannot_give_a_density():
    """An older ferric's result has no `density()`; the run must go on, cold, not fail."""
    eng = _run("leg", with_density=False)
    assert len(eng.calls) == 6
    assert all(c["dm0"] is None for c in eng.calls), "no density available: every SCF starts cold"


def test_a_non_converged_or_replayed_result_yields_no_density():
    assert _density_of(SimpleNamespace(converged=False, density=lambda: np.eye(2))) is None
    assert _density_of(SimpleNamespace(converged=True)) is None  # a replayed checkpoint line
    assert _density_of(SimpleNamespace(converged=True, density=lambda: (_ for _ in ()).throw(RuntimeError))) is None
    ok = _density_of(SimpleNamespace(converged=True, density=lambda: np.eye(2)))
    assert ok is not None and ok.shape == (2, 2)


def test_off_keeps_the_settings_and_so_the_digest_unchanged():
    assert "guess_from" not in FieldInteraction(basis="sto-3g").settings()
    assert FieldInteraction(basis="sto-3g", guess_from="leg").settings()["guess_from"] == "leg"


def test_an_unknown_mode_is_refused():
    with pytest.raises(ValueError, match="guess_from"):
        FieldInteraction(basis="sto-3g", guess_from="warm")
    assert GUESS_FROM == ("off", "leg", "pose")


def test_a_stub_scf_with_the_pre_guess_from_signature_still_works():
    """`scf` is a seam other suites replace: `dm0` must not be forced on a stub that cannot take it.

    tests/test_run_resume.py and tests/test_stage_reuse.py monkeypatch `FieldInteraction.scf` with stubs
    written against the signature this method had before `guess_from` existed -- `(self, ferric, mol, bs,
    charges, rung)` and `(self, *a)`. Passing `dm0=None` unconditionally raised
    `TypeError: ... got an unexpected keyword argument 'dm0'` and broke both suites in CI while every test
    here still passed, because these fakes replace `run_rhf`, not `scf`. `_climb` therefore passes `dm0`
    only when there IS a density, which is never in the default configuration.
    """
    seen: list[tuple] = []

    def old_signature_stub(self, ferric, mol, bs, charges, rung):  # no dm0, exactly as those suites write it
        seen.append((charges is None, rung))
        return SimpleNamespace(converged=True, iterations=3, energy=-1.0), 0.01

    cand = Candidate("c", "O")
    cand.poses = [Pose(("O", "H", "H"), np.array([[0.0, 0, 0], [0.96, 0, 0], [-0.3, 0.9, 0]]))]
    tier = FieldInteraction(basis="sto-3g")  # guess_from defaults to "off"
    with (
        mock.patch.object(FieldInteraction, "scf", old_signature_stub),
        mock.patch.dict(sys.modules, {"ferric": _Engine()}),
    ):
        tier.run([cand], {"field": [PointCharge(1.0, (5.0, 0.0, 0.0))]})

    assert seen == [(True, 0), (False, 0)], "one vacuum leg then one field leg, through the old-signature stub"
    assert cand.per_pose["dE_int"] == [pytest.approx(0.0)], "the stub returns one energy for both legs"
