# field_interaction

`smeltery.tiers.FieldInteraction`. The point-charge field's interaction energy with a pose: ΔE_int = E_RHF(in field) − E_RHF(vacuum), at the same geometry, with ferric.

## Computes

- **Quantity:** `dE_int`, unit `kcal/mol`. Per pose, including the polarisation the field induces. It is a difference, so it compares across formulas, which a total energy does not.
- Closed-shell RHF only. Two SCFs per pose (vacuum, then in the field).
- Needs `ctx["field"]`, a list of `PointCharge` in Å. A missing key is a bare `KeyError`, not an explained error.

## Native settings

`FieldInteraction.settings()` reports `method`, `basis`, `energy_conv`, `density_conv`, `max_iter`, `engine` and `field`.

| key | default |
|---|---|
| `method` | `RHF` |
| `basis` | `sto-3g` |
| `energy_conv` | `1e-10` |
| `density_conv` | `1e-08` |
| `max_iter` | `None` |
| `engine` | `ferric` |
| `field` | provenance of the pocket field after a run (file digest, pdb2pqr30 version, cutoff); `None` before |

`max_iter=None` leaves ferric's own iteration limit in force. In ferric 0.1.0rc7 that limit is 100: one measured field SCF of a 70-atom ligand in 6,458 charges stopped at 100 iterations unconverged and converged in 111 with `max_iter=200` (`benchmarks/danuglipron_halogen/ch3_diag/order_diag.json`). A value is passed to every SCF of the tier, vacuum and field.

`guess_from` ("off" by default) starts the **field** leg of a pose from the **vacuum** leg of that same pose
(`"leg"`), handing ferric the converged density as `run_rhf(dm0=...)` instead of a fresh MINAO guess. Same geometry,
same AOs, only the one-electron potential differs. **Whether it helps depends on how strong the field is, so measure
before enabling it.** Water in a 2-charge field at sto-3g saved iterations (11 to 9, 11 to 10); benzoic acid at
def2-svp in a pocket-like field LOST them, 10 to 17 (11.2 to 15.0 s), because a converged vacuum density solves the
*wrong* Hamiltonian -- that field is ~0.48 Ha of perturbation -- and DIIS spends iterations unlearning it, whereas
MINAO is built for the molecule. Either way the energy is unchanged: dE_int matched to 9 decimals, total energies to
2e-12 Ha. ferric's `warm_start` module pays off across an optimizer's SMALL geometry steps, which a vacuum/field pair
is not.

`guess_from = "pose"` (carrying a density from one pose to the next) is **refused in the constructor**, because it
cannot work through `dm0` at all: a pose is a rigid motion, the AO basis moves with the atoms, and the carried
density is not idempotent in the new overlap, so ferric rejects it on the electron count (measured: 9.93 of 10 on a
20-degree rotation, 63.42 of 64 on a 15-degree one). Carrying orbitals across geometries needs the Lowdin
re-orthonormalization inside `warm_start`, which `run_rhf` does not expose. `guess_from` is in `settings()`, and so in
the input digest, only when not `"off"`; a ferric whose result has no `density()` falls back to a cold guess rather
than failing.

`on_scf_failure` ("raise" by default) and `remedies` (a bounded ladder of `run_rhf` overrides, `guess` among them) are in `settings()` only when set. With `on_scf_failure = "drop"` a pose that fails every rung gets NaN in `per_pose["dE_int"]` and an entry in `FieldInteraction.failures` (candidate, pose, leg, reason, rungs tried); `smeltery run` then pairs over the poses that converged for both legs and records the drops (`docs/troubleshooting.md`). The tier never retries a rung.

## Cost

- **Cost:** 14.9 s; **Unit of work:** one pose, vacuum RHF plus field RHF; **System:** benzoic acid, 15 atoms, 51 basis functions, 36 SCF iterations in total, ferric 0.1.0 at commit 8637a5d, `RAYON_NUM_THREADS=1`, median of 5 repeats (14.0 to 16.3 s); **Basis:** STO-3G only; **Source:** `src/smeltery/data/cost_measurements.json`, produced by `scripts/measure_cost.py`
- All five measured molecules (seconds per pose, STO-3G): ethanol 21 bf 0.765; benzoic acid 51 bf 14.9; ibuprofen 93 bf 91.6 (the three calibration samples); aspirin 73 bf 43.5; 4-fluorobenzoic acid 55 bf 16.1 (held out). `estimate_cost()` scales the benzoic acid time by (nbf/51)^2.71, the exponent fitted on seconds per SCF iteration over the calibration samples (`src/smeltery/cost.py`, `fit_rhf_calibration`).
- **Basis dependence.** The model holds for STO-3G on that machine, single-threaded, and assumes the reference's iteration count; any other basis, or an element outside the STO-3G table, gets `predicted=None`. No def2-SVP RHF timing of this tier exists. The only recorded basis comparison is of ferric's DFT funnel run on benzoic acid analogues (`src/smeltery/cost.py`, module docstring; `docs/archive/ferric-site/pharma-use-case-coverage.md`): docking is 72.7% of that campaign at STO-3G and 39.8% at def2-svp, where DFT is 60.0%. That split inverts with the basis and is not a measurement of this RHF tier.

## Gates

- **G1, pose validity (applied by this tier).** `FieldInteraction.run` calls `require_passing_poses` on every candidate first; a pose that failed PoseBusters raises `PoseGateError`. A candidate with no report runs unless `ctx["require_pose_report"]` is true.
- **G3, electron parity (not applied by this tier).** Only `smeltery run` checks parity (`src/smeltery/planning.py`, `_check_parity`). The tier passes the SMILES' net formal charge to `ferric.Molecule.from_xyz_string` (`tests/test_charge_state.py`) and the multiplicity stays 1, so it scores a closed-shell singlet at that charge; ferric refuses an odd electron count (one H atom: `ValueError`, "inconsistent charge/multiplicity"). The CLI's parity check uses the same SMILES formal charge, so the two agree. The charge is whatever the SMILES carries: a carboxylic acid given as the neutral acid is scored as the neutral acid.
- Its own guards: SCF non-convergence of either calculation raises `RuntimeError`.
- **G4, unmeasured floor (applies to using the output).** `funnel.cut(tier=...)` refuses this tier because its floor is unmeasured; `smeltery run` then requires an explicit `[cut] floor` and records that it came from the config.

## Systematic floor

- **Floor (`dE_int`):** UNMEASURED
- `systematic_floor("dE_int")` returns `None` with the comment "charge-model / basis sensitivity not yet measured" (`src/smeltery/tiers.py`). `gates.charge_sensitivity` computes the charge-model part per run, and the `[charge_sensitivity]` method (`docs/methods.md`, `src/smeltery/methods/charge_sensitivity.py`) repeats a measurement under a second pdb2pqr force field and reports it in `results.charge_sensitivity`; it is not a stored number, and this page records no measured value. `smeltery floor measure` (`src/smeltery/floor_measure.py`) recomputes the sensitivity from stored per-pose energies of any number of PLB-style systems and pools them; with the two systems stored it refuses to give a default, so the floor stays UNMEASURED.
- Related, and not this tier's floor: the pose-ensemble ddE noise floor, **ddE noise floor:** 4.07 kcal/mol (`smeltery.pocket.DDE_NOISE_FLOOR_KCAL_MOL`). It is SEM·√2 at n = 100 poses of an UNPAIRED difference of two independently embedded ensembles, from a per-pose sd of 28.75 kcal/mol on danuglipron in 7LCJ (`experiments/danuglipron/RESULTS.md`, M13 table; cited as M4 to M14 in `src/smeltery/pocket/binding_energy.py`). It is pose-sampling noise, not a systematic error of RHF/STO-3G, and the record does not establish that its `pose_fit` quantity is this tier's `dE_int`. Paired differences have a smaller SEM: 0.221 to 0.615 kcal/mol for F-for-H and Cl-for-H on one paracetamol-like molecule with MMFF energies in the gas phase, recorded as provisional (`experiments/danuglipron/RESULTS.md`, M17). Not measured for this tier.

## Not licensed to claim

- A ranking of analogues whose ΔΔE differs by less than the noise the ensemble leaves. With the floor unmeasured the funnel has no number to separate them by; the 4.07 figure above is 2 to 4 times the 1 to 2 kcal/mol substituent effects (`src/smeltery/pocket/binding_energy.py`).
- A binding free energy. `dE_int` is a single-geometry electronic interaction energy at RHF/STO-3G: no dispersion, no solvation, no entropy, no relaxation of the pose or the pocket.
- A result for a charged or open-shell molecule (see G3 above).

## Evidence

- **Anchor:** `tests/test_anchors.py::test_empty_field_gives_exactly_zero_interaction`, `tests/test_anchors.py::test_self_pair_gives_exactly_zero_on_every_pose`
