# given_poses

`smeltery.methods.given_poses.SharedMotionPoses`. Builds every candidate's pose ensemble from that candidate's **own** supplied conformer, paired by one shared rigid motion. It scores nothing.

It is the alternative to [`paired_poses`](paired_poses.md). `paired_poses` copies the maximum common substructure's coordinates from the parent's pose, which needs a common core and so cannot pair a **topology change** — an analogue that deletes or inserts a linker atom. This tier copies no atom between molecules, so any topology pairs; in exchange it gives up the by-construction zero self-pair and takes the supplied geometry on trust.

Where the SDF comes from is not this tier's business, but one source is worth naming: `smeltery avogadro import`
writes exactly this file from a molecule a chemist edited in Avogadro 2, in this atom order and with provenance
saying which records were drawn by hand and which were embedded ([golden-path.md](../golden-path.md) step 5).

## Computes

- **Quantity:** none. It writes `Candidate.poses`, not a `per_pose` quantity (`produces()` is empty).
- Pose 0 of every candidate is that candidate's conformer exactly as supplied (read from an SDF by record name, in `AddHs(MolFromSmiles(smiles))` atom order, which is checked and not assumed).
- Pose *k* ≥ 1 applies **one** rigid motion — the same rotation and translation, about one shared pivot (`pivot`) — to every candidate. So pose *k* of every candidate is that candidate's own geometry moved by the same displacement, and what parent and analogue share (the field, the displacement) still cancels in a paired difference.
- The motion of pose *k* is drawn from `numpy.random.default_rng([seed, k])`: axis from `normal(3)` normalised, angle from `uniform(-jitter_deg, jitter_deg)`, shift from `uniform(-jitter_ang, jitter_ang)` per axis, in that order from one stream. This is the draw `scripts/run_plb_ddE.py` made for the committed cdk2 and tyk2 results.
- `scaffold_maps` stays empty: no core is searched and none is copied.

## Native settings

`SharedMotionPoses.settings()` reports these six keys. The core-copy knobs of `paired_poses` (`min_core_heavy`, `mcs_timeout_s`, `relax_unmapped`, `analogue_poses_given`, `parent_poses_given`) are **not** reported, because no core is searched; `[given_poses]` refuses a config that sets them in `[poses]`.

| key | default |
|---|---|
| `pairing` | `shared_rigid_motion` |
| `n_poses` | `6` |
| `seed` | (required; no default) |
| `jitter_deg` | `15.0` |
| `jitter_ang` | `0.5` |
| `pivot` | `parent_centroid` |

`pairing` is a constant, not a knob: it names the scheme so that a run under this tier can never share an input digest with a core-copied run. The two are different quantities and must not be compared.

## Cost

- **Cost:** UNMEASURED
- `estimate_cost()` is inherited from `PairedPoses` and returns `predicted=None`. The work is reading one SDF and applying `n_poses - 1` rigid motions per candidate: no MCS search, no embedding, no MMFF relaxation, so it is expected to be cheaper than `paired_poses`. That expectation is not a measurement and no timing has been taken.

## Gates

- **G1, pose validity (applies to this tier's output, not run by it).** The tier calls no gate. Unlike `paired_poses` it builds no core/substituent junction, so its poses do not fail PoseBusters' `bond_lengths`, `bond_angles` or `internal_energy` for that reason, and `relax_unmapped` has no counterpart here: a supplied conformer is never relaxed. What its poses *can* fail is `minimum_distance_to_protein`, when the shared motion moves the whole set into the receptor; because the motion is shared, such a failure appears at the same pose index for every candidate (measured on PLB cdk8: at `seed = 1` pose 3 failed for all six ligands).
- Its own guards: a candidate with no record in the file, a record with no conformer, and a record whose element sequence is not that of the SMILES with hydrogens added all raise `ValueError`; an unknown `pivot` raises `ValueError`.

## Systematic floor

- **Floor:** NONE. The tier produces no quantity, so `systematic_floor()` raises `KeyError` for any name.

## Not licensed to claim

- That the supplied poses are bound poses. Only the atom order and the presence of a conformer are checked; the coordinates are taken as given, from whatever source wrote the file.
- That a zero self-pair certifies anything about the geometry. Two records of the same molecule give an identical ΔΔE of 0 because the two legs are the same numbers, not because a mapping was verified — a weaker guarantee than `paired_poses`' by-construction copy.
- That its ΔΔE is comparable with a `paired_poses` ΔΔE. The pose ensembles differ (own core versus copied core), so the quantities differ; `settings()["pairing"]` records which was used.
- That the shared motion explores binding modes. It is one rigid perturbation of the supplied conformers, not a search.

## Evidence

- **Anchor:** `tests/test_given_poses.py::test_self_pair_is_bit_identical`, `tests/test_given_poses.py::test_pose_k_applies_the_same_rigid_motion_to_every_ligand`, `tests/test_given_poses.py::test_no_atom_is_copied_from_the_parent`
- **Pairs a topology change:** `tests/test_given_poses.py::test_a_topology_change_pairs_where_a_core_copy_would_refuse`
- **Refusals:** `tests/test_given_poses.py::test_a_candidate_missing_from_the_file_is_refused`, `tests/test_given_poses.py::test_a_record_whose_atom_order_is_not_the_smiles_order_is_refused`
- **Prior art for the scheme:** `docs/benchmarks/plb_plan.md` section 3.2 and `scripts/run_plb_ddE.py`, which defined this pairing for the committed cdk2 and tyk2 results.
