# paired_poses

`smeltery.tiers.PairedPoses`. Builds the parent's pose ensemble and, for each analogue, pose *i* on the parent's pose *i*. It scores nothing.

## Computes

- **Quantity:** none. It writes `Candidate.poses`, not a `per_pose` quantity (`produces()` is empty).
- The parent gets `n_poses` ETKDG conformers, MMFF94-optimised, aligned onto conformer 0, each given a seeded rigid jitter. With `parent_poses_given=True` the parent's existing poses (for example from `docking`) are used unjittered.
- Analogue pose *i*: every atom the maximum common substructure maps onto the parent is copied exactly from parent pose *i*; unmapped atoms come from a fresh embedding aligned onto the core. A molecule paired with itself therefore gets identical coordinates and a per-pose difference of exactly 0.0.
- With `analogue_poses_given=True`, an analogue that already has poses keeps its first pose as pose 0 of the pair: its non-core atoms are used as given, and every core atom is still copied exactly from parent pose *0*. Poses 1 onward are built as above.

## Native settings

`PairedPoses.settings()` reports these nine keys, taken straight from the dataclass fields (`src/smeltery/tiers.py`).

| key | default |
|---|---|
| `n_poses` | `6` |
| `seed` | `20261005` |
| `jitter_deg` | `15.0` |
| `jitter_ang` | `0.5` |
| `min_core_heavy` | `3` |
| `mcs_timeout_s` | `10` (too short for drug-sized molecules: 9 of the 12 danuglipron halogen analogues time out and raise `NoCommonCoreError`; the exact search took 2 to 75 s there, so the example passes 900; `docs/benchmarks/danuglipron_halogen.md`) |
| `parent_poses_given` | `False` |
| `relax_unmapped` | `False` |
| `analogue_poses_given` | `False` |

A tenth key, `first_pose_index`, is reported only when it is not 0: analogue pose i then embeds its unmapped atoms
with seed `seed + first_pose_index + i`, the seed it had before the leading poses were dropped (`[bound_pose]
skip_first` sets it).

## Cost

- **Cost:** 0.0862 s; **Unit of work:** `PairedPoses(n_poses=6).run` on a parent and one analogue (6 parent poses plus 6 paired analogue poses); **System:** benzoic acid paired with 4-fluorobenzoic acid, 15 atoms each, RDKit 2026.03.6, Python 3.11.14, one thread, box load average 41.4 on 12 cores, median of 5; **Basis:** none (no basis set; RDKit embedding and MMFF94); **Source:** `docs/tiers/measurements.json`, produced by `scripts/measure_tier_costs.py`
- `estimate_cost()` returns `predicted=None` (`src/smeltery/tiers.py`, `PairedPoses.estimate_cost`); the number above is the measurement, not a model. One measurement on one pair: it says nothing about how the cost grows with atom count, `relax_unmapped=True`, or a large `mcs_timeout_s`.

## Gates

- **G2, common core (applied by this tier).** `PairedPoses._paired` raises `NoCommonCoreError` when the MCS search times out, finds no core, finds fewer than `min_core_heavy` heavy atoms, or maps only part of a molecule identical to the parent. It never returns a degraded mapping.
- **G1, pose validity (applies to this tier's output, not run by it).** Analogue poses built by pairing fail PoseBusters at the junction between the copied core and the new substituent unless `relax_unmapped=True` (`README.md`, Example section; `src/smeltery/planning.py`, `_run_gates`). The tier does not call `require_passing_poses`. Every quantum and force-field tier calls `require_passing_poses`, which runs an always-on geometry check (`smeltery.gates.pose_geometry_problems`: composition, connectivity by the Open Babel bond rule, and per-bond length when the atom order matches the SMILES). It refuses a pose in which an atom is stranded from its molecule, in seconds and before any SCF. With the default `relax_unmapped=False` the junction can strand a substituent: a halogen 3.3 to 8.2 Å from its carbon, and 23 of 28 poses in one halogen-scan configuration, were refused this way. The check is a sanity floor, not PoseBusters: a pose can pass it and still fail `bond_lengths`.
- Its own guards: `parent_poses_given` with no parent poses, or with poses whose atom order differs from the SMILES, raises `ValueError`; an embedding that yields fewer than `n_poses`, or an unconverged or untypable MMFF relaxation, raises `RuntimeError`.

## Systematic floor

- **Floor:** NONE. The tier produces no quantity, so `systematic_floor()` raises `KeyError` for any name.

## Choosing the parent when the parent is docked

Because an analogue's core is copied from the parent's pose and only its unmapped atoms are embedded, an analogue
**larger** than the parent must fit its substituent into whatever room the parent's pose left. When the parent comes
from a search (`[docking]`, which docks the parent only) or a bound conformer, that room is fixed before any analogue
is seen, so a series whose analogues grow tends to fail PoseBusters' `minimum_distance_to_protein` in proportion to
how much they grow.

Measured on PLB cdk8 (6 poses each, 12 Å field, chain A of 5HNB): with the 26-heavy-atom `lig_19` as the docked
parent, the two 30-heavy-atom analogues failed 6 of 6 and 5 of 6 poses, the 28-heavy-atom ones 4 of 6 and 3 of 6, and
the 25-heavy-atom one 0 of 6 — while the docked parent itself passed all 22 checks on all 6 poses, 0.17 Å from the
crystal centroid. Making the largest member (`lig_39`, 30 heavy atoms) the parent cut the failures from 20 poses
across 5 analogues to 7 across 3.

So: **when the parent is docked, prefer the largest member of the series as the parent.** ΔΔG from a benchmark is a
difference between stored values, so re-referencing the series to another parent changes only the sign convention
(`smeltery.benchmark.ddg_between`). An analogue that is not a substitution at all — one that deletes or inserts a
linker atom — cannot be paired this way whatever the parent is; use [`given_poses`](given_poses.md).

## Not licensed to claim

- That the poses are bound poses. The jitter is a seeded rigid perturbation "to mimic the spread of docked poses" (docstring), not a search.
- That the analogue geometry is relaxed, unless `relax_unmapped=True`; and with it on, that the ΔΔE is unchanged, since it moves the substituent.
- That a zero self-pair certifies the mapping. It certifies that mapped atoms are copied; it was shown in the campaign (`experiments/danuglipron/RESULTS.md`, M17) that a wrong atom correspondence is pinned to the parent's coordinates and measures as zero drift.

- That a given analogue pose is a bound pose. Only its atom order and the position of its core are checked (each mapped heavy atom within 0.5 Å of parent pose 0); the non-core atoms are taken as supplied.

## Evidence

- **Anchor:** `tests/test_anchors.py::test_self_pair_gives_exactly_zero_on_every_pose`, `tests/test_anchors.py::test_analogue_core_is_copied_exactly_from_the_parent_pose`
