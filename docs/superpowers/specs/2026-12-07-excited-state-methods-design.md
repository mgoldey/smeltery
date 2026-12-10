# Excited-state methods: one interface over TDDFT, RPA, CIS, GW-BSE and ΔSCF

Date: 2026-12-07. Status: design and first implementation, requested by the user. Builds on the excited-state tier of
[2026-12-06-excited-active-learning-design.md](2026-12-06-excited-active-learning-design.md).

## Why

The dye and BHQ-quencher campaign optimises photophysics, so the quantity of interest is an excitation energy (an
absorption maximum in nm, or S1 in eV), not a binding energy. `ExcitedStates` already wraps ferric's linear-response
solvers, but only under ferric's own method names (`tda`, `casida`, `bse-tda`), and it has no state-specific method.
The user asked for excited-state spectra "in a general concept": one interface that names the five families a
chemist reaches for (TDDFT, RPA, CIS, GW-BSE, ΔSCF), dispatches each to the ferric call that backs it, and says
plainly which variants ferric cannot back yet.

## The method table (`smeltery.excited_methods`)

Every method the tier accepts is one `ExcitedMethod` row: its family, whether it is implemented, the ferric call
behind it, whether it takes a functional (`optional`, `forbidden`, `required`), whether it returns the lowest
`n_roots` roots or one targeted state, whether it gives oscillator strengths, whether it takes implicit solvent, the
quantities it produces, and, for an unimplemented row, why.

| method | family | ferric call | functional | states | f | solvent | implemented |
|---|---|---|---|---|---|---|---|
| `tda` | tddft | `run_tddft(method="tda")` | optional (None = CIS) | roots | yes | yes | yes |
| `casida` | tddft | `run_tddft(method="casida")` | optional (None = TDHF) | roots | yes | yes | yes |
| `cis` | cis | `run_tddft(method="tda", functional=None)` | forbidden | roots | yes | yes | yes |
| `rpa` | rpa | `run_tddft(method="casida", functional=None)` | forbidden | roots | yes | yes | yes |
| `drpa` | rpa | none | forbidden | roots | yes | no | **no** |
| `bse-tda` | gw-bse | `run_bse_tda` (G0W0@HF) | forbidden | roots | yes | no | yes |
| `bse` | gw-bse | none | forbidden | roots | yes | no | **no** |
| `delta-scf` | delta-scf | `run_rhf`/`run_dft` + `run_uhf`/`run_uks` with MOM | optional (None = HF) | S1 (and T1) | no | no | yes |

- **RPA** follows the quantum-chemistry name and ferric's own alias: the full (A, B) linear response on an HF
  reference, which is TDHF. `cis` is its Tamm-Dancoff half. Physicists' RPA, the direct (Coulomb-only, TD-Hartree)
  response that builds GW's screened interaction, is `drpa`, declared and unimplemented: ferric's `run_tddft` has no
  Hartree-only kernel, and its `run_drpa` is a ground-state correlation energy, not an excitation solver.
- **GW-BSE** is `bse-tda` on G0W0@HF quasiparticles, ferric's only BSE entry point. Full BSE (`bse`, with the B
  block) is declared and unimplemented.
- **Unimplemented means refused.** Asking for `drpa` or `bse` raises `ExcitedMethodUnavailable` with the reason at
  construction; nothing returns empty or silently falls back to another method.
- **Same calculation, same tier id.** `cis` and `tda` without a functional run the identical ferric call, so their
  `method_tier()["id"]` is the same (`tda-hf/<basis>`) and their labels pool; likewise `rpa` and `casida-hf`. The
  record keeps the name that was asked for in `method_tier()["method"]` and adds `family`.

## ΔSCF (`delta-scf`)

A state-specific excitation built in smeltery from ferric's SCF solvers, singlet closed-shell molecules only:

1. Ground state: RHF (`functional=None`) or RKS (`run_dft`), energy E0 and orbitals C.
2. Mixed state: an Ms = 0 determinant with one beta electron moved HOMO−h → LUMO+p (`delta_scf_transition=(h, p)`,
   default `(0, 0)`), started from that density (`dm0`) and held there by MOM against the starting orbitals
   (`mom_reference="initial"`), UHF or UKS: energy E_mix.
3. Triplet: the Ms = 1 determinant of the same promotion, same start and MOM rule: energy E_T.
4. Ziegler spin purification: E_S = 2 E_mix − E_T. So S1 = E_S − E0 and T1 = E_T − E0.

A mixed state that lands within `delta_scf_collapse_eV` of E0 has variationally collapsed to the ground state and
raises; so does an unconverged SCF. ΔSCF gives no oscillator strength, so it produces `S1_eV` only: `lambda_max_nm`,
`E_max_eV`, `f_max` and `f_S1` stay NaN (null in a record), and `produces()` and `systematic_floor()` only name
`S1_eV`. The per-conformer `{E0, E_mixed, E_triplet, S1_eV, T1_eV}` are kept in `ExcitedStates.delta_scf[name]`.
ΔSCF refuses `solvent=`: an SCF in PCM equilibrates the solvent to each state, which is not vertical absorption.

## Spectra

`broadened_spectrum(spectra, nm_grid, fwhm_eV)` turns the stick spectra into a conformer-averaged Gaussian band
(broadened in energy, sampled on a wavelength grid, in units of oscillator strength per eV), the curve to lay over a
measured absorption spectrum. It is a reading of the sticks, not a vibronic band; the width is the caller's choice
and is recorded nowhere as a property of the molecule.

## The loop objective

`smeltery al run --quantity` (from the earlier spec) picks the results key, but the loop's history contract is
"lower is better" (`batch_best = min(...)`), so an absorption maximum to push red, or a quencher band to match a
fluorophore's emission, could not be expressed. An `Objective` (quantity plus `min`, `max`, or a target value) turns
each value into a lower-is-better score: `max` negates, a target scores the distance to it. `--direction` and
`--target-value` set it; with neither, the quantity's known direction is used (`core_record.quantity_direction`)
and a quantity with none is minimised, the loop's lower-is-better contract. A `paired_ddE` loop's manifest is byte-for-byte unchanged; any other
objective adds `objective` to the manifest and the raw `value` beside each `score`, and a resume with a different
objective is refused.

What this does **not** do: make `smeltery run` compute excitations. The loop screens through the pocket funnel
(`mcp.screening`), which has no excited-state stage, so an iteration's record carries no `lambda_max_nm` row yet.
Closing that needs an excited-state screen: a ligand-only target class, a funnel stage that runs `ExcitedStates` on
each candidate and writes `excited_record.results_block` rows into the run record, and job-spec plumbing for the
tier's settings. That touches `cli.py`, `jobs.py` and the screening plan, which other open work is changing, so it is
left as the next step. (Built since, as `smeltery.excited_screen` and `al run --excited`: an in-process screen with no
target, not a funnel stage or a campaign job, with its own attestation core record (`smeltery.excited_core`) and a
price from measured CPU time; see docs/active-learning.md.)

## Floors

Every quantity of every method keeps `systematic_floor() is None`. A floor is a measured method-versus-experiment
error, and none of these methods has been run against the collaborator's spectra; `funnel.cut(tier=...)` therefore
refuses to cut on them, as it should. The recipe for a floor, per method tier: run the tier on the measured set,
take the MAE (signed and absolute) of `lambda_max_nm` against the lab maxima with `excited_record.validate`, and
record it in `docs/tiers/measurements.json` with the system, basis and source the tier-doc test demands.

## Tests

`tests/test_excited_methods.py` runs without RDKit or ferric: the method table, the refusals, the functional and
solvent rules, the tier ids, the ΔSCF start densities and Ziegler arithmetic, the ΔSCF and RPA dispatch against a
fake ferric, broadening, and the objective transform. The ferric-backed smoke runs stay in `tests/test_excited.py`.
