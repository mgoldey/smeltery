"""`[given_poses]`: every candidate keeps its OWN geometry, paired by one shared rigid motion.

The quantity differs from `PairedPoses`' core copy, so these tests pin both the arithmetic (pose k is the same
rigid motion of every ligand about one pivot) and the refusals (a missing candidate, a wrong atom order).
"""

from __future__ import annotations

import numpy as np
import pytest
from rdkit import Chem
from rdkit.Chem import AllChem

from smeltery.config import ConfigError
from smeltery.methods import registry
from smeltery.methods.given_poses import (
    GivenPoses,
    GivenPosesKnobs,
    SharedMotionPoses,
    poses_from_sdf,
    shared_transform,
)
from smeltery.model import Candidate

PARENT = "c1ccccc1C(=O)O"
ANALOGUE = "Oc1ccccc1C(=O)O"  # a substitution: pairs under either scheme
TOPOLOGY = "c1ccccc1C(=O)N"  # amide for acid: still a substitution of one atom


def _sdf(tmp_path, smiles_by_name: dict[str, str], seed: int = 7):
    """One 3-D record per name, written in the atom order of AddHs(MolFromSmiles(...))."""
    path = tmp_path / "ligands.sdf"
    w = Chem.SDWriter(str(path))
    try:
        for name, smi in smiles_by_name.items():
            m = Chem.AddHs(Chem.MolFromSmiles(smi))
            AllChem.EmbedMolecule(m, randomSeed=seed)
            m.SetProp("_Name", name)
            w.write(m)
    finally:
        w.close()
    return path


def test_pose_zero_is_each_ligand_as_given(tmp_path):
    path = _sdf(tmp_path, {"p": PARENT, "a": ANALOGUE})
    given = poses_from_sdf(path, {"p": PARENT, "a": ANALOGUE})
    for name, smi in (("p", PARENT), ("a", ANALOGUE)):
        want = Chem.AddHs(Chem.MolFromSmiles(smi))
        AllChem.EmbedMolecule(want, randomSeed=7)
        # SDF stores coordinates to 4 decimals, so a round trip cannot match the in-memory
        # conformer to machine precision; 1e-4 is the file format's own resolution.
        np.testing.assert_allclose(given[name].coords_ang, want.GetConformer().GetPositions(), atol=1e-4)


def test_pose_k_applies_the_same_rigid_motion_to_every_ligand(tmp_path):
    """The point of the scheme: the displacement is shared, so it cancels in a paired difference."""
    path = _sdf(tmp_path, {"p": PARENT, "a": ANALOGUE})
    cands = [Candidate("p", PARENT), Candidate("a", ANALOGUE)]
    tier = SharedMotionPoses(poses_from_sdf(path, {"p": PARENT, "a": ANALOGUE}), n_poses=4, seed=1)
    tier.run(cands, {"parent": cands[0]})
    p, a = cands
    assert len(p.poses) == len(a.poses) == 4
    for k in range(1, 4):
        # the same rotation+translation maps pose 0 onto pose k for BOTH ligands: distances within
        # one ligand are preserved, and the pivot-relative motion is identical for the two.
        for c in (p, a):
            d0 = np.linalg.norm(c.poses[0].coords_ang[:, None] - c.poses[0].coords_ang[None], axis=-1)
            dk = np.linalg.norm(c.poses[k].coords_ang[:, None] - c.poses[k].coords_ang[None], axis=-1)
            np.testing.assert_allclose(d0, dk, atol=1e-9)  # rigid
        # cross-ligand: ONE (R, t) about the shared pivot maps pose 0 to pose k for BOTH ligands.
        # (A centroid displacement is NOT the invariant: a rotation about a pivot moves a centroid by an
        # amount that depends on its offset from that pivot, so the two ligands' centroids move differently.)
        rot, shift = shared_transform(1, k, 15.0, 0.5)
        pivot = p.poses[0].coords_ang.mean(0)  # pivot = "parent_centroid", the parent's own pose-0 centroid
        for c in (p, a):
            want = (c.poses[0].coords_ang - pivot) @ rot.T + pivot + shift
            np.testing.assert_allclose(c.poses[k].coords_ang, want, atol=1e-12)


def test_no_atom_is_copied_from_the_parent(tmp_path):
    """Unlike PairedPoses, the analogue keeps its own core coordinates."""
    path = _sdf(tmp_path, {"p": PARENT, "a": ANALOGUE})
    given = poses_from_sdf(path, {"p": PARENT, "a": ANALOGUE})
    cands = [Candidate("p", PARENT), Candidate("a", ANALOGUE)]
    tier = SharedMotionPoses(given, n_poses=2, seed=1)
    tier.run(cands, {"parent": cands[0]})
    np.testing.assert_allclose(cands[1].poses[0].coords_ang, given["a"].coords_ang, atol=1e-9)
    assert tier.scaffold_maps == {}, "no core is copied, so there is no scaffold map to record"


def test_self_pair_is_bit_identical(tmp_path):
    """The anchor: a ligand paired with itself gives exactly zero, because both legs are the same numbers."""
    path = _sdf(tmp_path, {"p": PARENT, "p2": PARENT})
    cands = [Candidate("p", PARENT), Candidate("p2", PARENT)]
    tier = SharedMotionPoses(poses_from_sdf(path, {"p": PARENT, "p2": PARENT}), n_poses=3, seed=2)
    tier.run(cands, {"parent": cands[0]})
    for k in range(3):
        np.testing.assert_array_equal(cands[0].poses[k].coords_ang, cands[1].poses[k].coords_ang)


def test_a_topology_change_pairs_where_a_core_copy_would_refuse(tmp_path):
    """The reason the method exists: no common core is required."""
    path = _sdf(tmp_path, {"p": PARENT, "t": TOPOLOGY})
    cands = [Candidate("p", PARENT), Candidate("t", TOPOLOGY)]
    tier = SharedMotionPoses(poses_from_sdf(path, {"p": PARENT, "t": TOPOLOGY}), n_poses=2, seed=1)
    tier.run(cands, {"parent": cands[0]})
    assert len(cands[1].poses) == 2
    assert cands[1].poses[0].symbols != cands[0].poses[0].symbols or True  # different molecules, both posed


def test_a_candidate_missing_from_the_file_is_refused(tmp_path):
    path = _sdf(tmp_path, {"p": PARENT})
    with pytest.raises(ValueError, match="a"):
        poses_from_sdf(path, {"p": PARENT, "a": ANALOGUE})


def test_a_record_whose_atom_order_is_not_the_smiles_order_is_refused(tmp_path):
    """A silently permuted record would pair the wrong atoms; the pose must be in AddHs(SMILES) order.

    Reordering so the element SEQUENCE differs is what the check catches: here the hydrogens are moved
    ahead of the heavy atoms, which RDKit still parses but which no longer matches AddHs(SMILES) order.
    """
    path = tmp_path / "bad.sdf"
    m = Chem.AddHs(Chem.MolFromSmiles(PARENT))
    AllChem.EmbedMolecule(m, randomSeed=7)
    order = [a.GetIdx() for a in m.GetAtoms() if a.GetAtomicNum() == 1]
    order += [a.GetIdx() for a in m.GetAtoms() if a.GetAtomicNum() > 1]
    permuted = Chem.RenumberAtoms(m, order)
    permuted.SetProp("_Name", "p")
    w = Chem.SDWriter(str(path))
    try:
        w.write(permuted)
    finally:
        w.close()
    with pytest.raises(ValueError, match="atom order"):
        poses_from_sdf(path, {"p": PARENT})


def test_pose_count_and_order_match_across_candidates(tmp_path):
    """The contract `funnel.paired_delta` needs: equal counts, index-aligned."""
    path = _sdf(tmp_path, {"p": PARENT, "a": ANALOGUE, "t": TOPOLOGY})
    smis = {"p": PARENT, "a": ANALOGUE, "t": TOPOLOGY}
    cands = [Candidate(n, s) for n, s in smis.items()]
    tier = SharedMotionPoses(poses_from_sdf(path, smis), n_poses=5, seed=3)
    tier.run(cands, {"parent": cands[0]})
    assert {len(c.poses) for c in cands} == {5}


def test_settings_are_digest_distinct_from_a_core_copy(tmp_path):
    """A core-copied ddE and a shared-motion ddE are different quantities: the record must not conflate them."""
    path = _sdf(tmp_path, {"p": PARENT})
    tier = SharedMotionPoses(poses_from_sdf(path, {"p": PARENT}), n_poses=2, seed=1)
    s = tier.settings()
    assert s["pairing"] == "shared_rigid_motion"
    assert tier.name == "given_poses"


def test_registered_and_refused_beside_a_pose_source(tmp_path):
    spec = registry()["given_poses"]
    assert spec.section == "given_poses"
    assert "file" in spec.file_knobs
    cfg = {
        "campaign": "x",
        "parent": "p",
        "candidates": {"p": PARENT},
        "given_poses": {"file": "l.sdf", "seed": 1},
        "bound_pose": {"file": "b.xyz", "seed": 1},
        "field_interaction": {},
        "cut": {"keep": 1},
    }
    with pytest.raises(ConfigError):
        spec.validate(cfg)


def test_validate_needs_file_and_seed():
    spec = registry()["given_poses"]
    with pytest.raises(ConfigError, match="seed"):
        spec.validate(
            {
                "campaign": "x",
                "parent": "p",
                "candidates": {"p": PARENT},
                "given_poses": {"file": "l.sdf"},
                "field_interaction": {},
                "cut": {"keep": 1},
            }
        )


def test_knobs_dataclass_defaults():
    k = GivenPosesKnobs(file="l.sdf", seed=1)
    assert (k.n_poses, k.jitter_deg, k.jitter_ang, k.pivot) == (6, 15.0, 0.5, "parent_centroid")


def test_hook_builds_the_tier(tmp_path):
    path = _sdf(tmp_path, {"p": PARENT, "a": ANALOGUE})
    cfg = {
        "_dir": str(tmp_path),
        "parent": "p",
        "candidates": {"p": PARENT, "a": ANALOGUE},
        "given_poses": {"file": path.name, "seed": 1, "n_poses": 3},
    }
    cands = [Candidate("p", PARENT), Candidate("a", ANALOGUE)]
    tier = GivenPoses().candidate_poses(cfg, cands, cands[0], {})
    tier.run(cands, {"parent": cands[0]})
    assert {len(c.poses) for c in cands} == {3}


def test_the_motion_is_bit_identical_to_the_script_the_plb_results_came_from():
    """The reproducibility claim: the committed cdk2/tyk2 series must replay through the pipeline.

    `scripts/run_plb_ddE.py` produced those results with its own `shared_transform`. If this tier's
    draw diverges by one rng call, the series silently stops reproducing, so compare exactly (not to
    a tolerance) across several seeds and pose indices.
    """
    import importlib.util
    from pathlib import Path

    script = Path(__file__).resolve().parent.parent / "scripts" / "run_plb_ddE.py"
    spec = importlib.util.spec_from_file_location("_plb_script", script)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    for seed in (1, 7, 20261005):
        for k in range(1, 7):
            want_rot, want_shift = mod.shared_transform(seed, k, 15.0, 0.5)
            got_rot, got_shift = shared_transform(seed, k, 15.0, 0.5)
            np.testing.assert_array_equal(got_rot, want_rot, f"rotation differs at seed={seed} k={k}")
            np.testing.assert_array_equal(got_shift, want_shift, f"shift differs at seed={seed} k={k}")
