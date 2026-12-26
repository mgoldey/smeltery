# excited_states

`smeltery.excited.ExcitedStates`. A descriptor tier: singlet excited states per conformer through ferric, over five method families (`smeltery.excited_methods.METHODS`), reduced to an absorption maximum and the lowest root. For dye and quencher campaigns (e.g. BHQ-type azo quenchers), validated against a collaborator's measured spectra. Each conformer is one per-pose sample, so a candidate's value is a conformer mean with its SEM.

## Methods

| `method` | family | ferric call | functional | gives |
|---|---|---|---|---|
| `tda` | TDDFT | `run_tddft(method="tda")` | optional (none: CIS) | lowest `n_roots` roots with oscillator strengths |
| `casida` | TDDFT | `run_tddft(method="casida")` | optional (none: TDHF) | lowest `n_roots` roots with oscillator strengths |
| `cis` | CIS | `run_tddft(method="tda")` on RHF | none | lowest `n_roots` roots with oscillator strengths |
| `rpa` | RPA | `run_tddft(method="casida")` on RHF (TDHF) | none | lowest `n_roots` roots with oscillator strengths |
| `drpa` | RPA | `run_tddft(method="casida", kernel="hartree")` on RHF | none | direct RPA (TD-Hartree: Δε plus the Coulomb term, no exchange); lowest `n_roots` roots |
| `bse-tda` | GW-BSE | `run_bse_tda` (G0W0@HF, or G0W0@KS with `xc=`) | optional (none: G0W0@HF) | lowest `n_roots` roots with oscillator strengths |
| `bse` | GW-BSE | `run_bse_full` (as `bse-tda`, with the B block) | optional (none: G0W0@HF) | lowest `n_roots` roots with oscillator strengths; roots sit slightly below `bse-tda` |
| `delta-scf` | ΔSCF | `run_rhf`/`run_dft`, then MOM-held `run_uhf`/`run_uks` | optional (none: HF) | S1 only (Ziegler 2E_mix − E_T), no oscillator strength |

`drpa` needs a ferric with `run_tddft(kernel=)` and `bse` one with `run_bse_full` (both in ferric 0.1.0rc14 and later, which uv.lock pins). On a ferric without them the method is refused with `ExcitedMethodUnavailable` naming the missing feature. `drpa` has no implicit-solvent response. A functional on `bse-tda` / `bse` is the Kohn-Sham starting point of the quasiparticles (ferric's `xc=`, G0W0@KS; the tier id reads `g0w0@<functional>`): a different approximation from G0W0@HF, which ferric says moves the excitation energies by an eV or more, and its kernel has no exchange-correlation term. A solvent on them is IEF-PCM in the reference SCF and the BSE kernel's response term; see `bse_solvent_model` below. These BSE options need ferric 0.1.0rc15 or later and are checked against the ferric in use, keyword by keyword: an older ferric refuses them with `ExcitedMethodUnavailable` naming the missing keyword, and still runs a G0W0@HF vacuum BSE, which passes none of them. ferric validates `drpa` against PySCF (≤5e-6 eV) and `bse` against an independent numpy BSE built on PySCF's TDHF conventions; there is no comparison with a published BSE code, so `bse` is not validated against external BSE numbers. `cis` and `tda` without a functional are one ferric call and share a tier id, as do `rpa` and `casida` without one.

## In a pipeline

A config with an `[excited_states]` table instead of a pocket is run by `smeltery run` through `smeltery.excited_run`: each candidate is computed once, and the cut ranks the analogues by `target_offset_nm` = |`lambda_max_nm` − `target_nm`| relative to the parent (lower is better, the parent is 0). The table holds `target_nm` and the tier's settings (`preset`, `method`, `functional`, `basis`, `solvent`, `solvent_response`, `n_roots`, `n_conformers`, `seed`, `geometry_optimization`, `band`, `f_bright`), the same knobs the Bench pipeline editor offers; the absorption window stays 250–1000 nm and the conformer weighting uniform. It cannot be combined with `[pocket]`, `[structure]`, docking, poses, gates or a field tier.

- The floor is the tier's own `systematic_floor("lambda_max_nm")`; it bounds a difference of offsets too, since two dyes' distances to one target cannot differ by more than their bands do. A tier without a measured floor is refused unless `[cut] floor` is set, and the record then says the floor came from the config.
- The two molecules' conformers are not paired, so an analogue's SEM combines the two conformer SEMs. With `n_conformers = 1` it is 0 and the floor is the whole uncertainty: that is the protocol the 31 nm floor was measured with, one optimised geometry per dye.
- The run record follows the GUI contract with `results.quantity = "target_offset_nm"` and `results.units` in nm, and `excited.jsonl` beside it holds one `smeltery.excited/1` record per candidate. It writes no poses, field or receptor, so Bench shows the ranking and says the run has no pose output. `--only-candidate`, `--combine` and `--temporal` are refused.
- `src/smeltery/prebuilt/azo-dyes/` is the worked example: eight azo dyes from the calibration, measured in dichloromethane, ranked against a 520 nm target.

## Computes

- **Quantity:** `lambda_max_nm`, unit `nm`: the absorption maximum, the brightest root whose wavelength lies in `window_nm` with `f >= f_bright` (with `band="first"`, the lowest-energy such root); `NaN` when no root in the window is bright enough (a molecule whose only low root is dark, like formaldehyde's n→π*).
- **Quantity:** `E_max_eV`, unit `eV`: that root's excitation energy.
- **Quantity:** `f_max`, unit `dimensionless`: that root's length-gauge oscillator strength.
- **Quantity:** `S1_eV`, unit `eV`: the lowest root, bright or not (a dark S1 below a bright S2 is common in azo dyes).
- **Quantity:** `f_S1`, unit `dimensionless`: the lowest root's oscillator strength.
- `delta-scf` writes `S1_eV` only; the other four stay `NaN` (null in a record), and `produces()` names `S1_eV` alone. Its ground, mixed and triplet energies and T1 per conformer stay in `ExcitedStates.delta_scf[name]`.
- `broadened_spectrum(spectra, nm_grid, fwhm_eV, weights=None)` turns the sticks into a conformer-averaged Gaussian band (oscillator strength per eV; a Gaussian in energy, not a vibronic shape) to lay over a measured spectrum. `weights` are the conformers' Boltzmann weights when the tier weighted them (`tier.weights[name]`); without them it is the uniform average, as before.
- The full per-conformer spectra (every root) stay in `ExcitedStates.spectra[name]` and, when a `ctx` is passed, in `ctx["excited_states"][name]`, for use as features or a per-molecule record (`src/smeltery/excited_record.py`).

## Native settings

| key | default |
|---|---|
| `preset` | `None` |
| `method` | `tda` |
| `functional` | `None` |
| `basis` | `def2-svp` |
| `auxbasis` | `def2-universal-jkfit` |
| `n_roots` | `6` |
| `spin` | `singlet` |
| `n_conformers` | `3` |
| `seed` | `61453` |
| `window_nm` | `[250.0, 1000.0]` |
| `f_bright` | `0.01` |
| `solvent` | `None` |
| `delta_scf_transition` | `[0, 0]` |
| `delta_scf_collapse_eV` | `0.05` |

Four opt-in settings are absent from `settings()` (and so from every earlier record and cache key) until they are set: `conformer_weighting` (`mmff-boltzmann`, with `temperature_K`, default 298.15), `geometry_optimization` (`pbe-svp`: each conformer relaxed at PBE/def2-SVP in vacuum first; a conformer that does not converge in 150 steps is refused), and `band` (`first`: `lambda_max_nm` is the lowest-energy root with `f >= f_bright` in the window instead of the brightest one; default `brightest`). Each adds a suffix to the tier id (`+boltz[...]`, `+opt[pbe-svp]`, `+band[first]`).

Two more opt-in settings are for `bse-tda` and `bse` only (ferric 0.1.0rc15). `bse_solver = "davidson"` (default `dense`) solves for the lowest `n_roots` matrix-free instead of building the dense matrices; ferric holds its roots to the dense ones within its Davidson tolerance, so it appears in `settings()` but not in the tier id. `bse_solvent_model` (needs `solvent`) chooses how the solvent enters: `response` (the default: only the PCM response term in the kernel), `state-specific` (also each orbital's diagonal polarisation self-energy and the solvent's screening of the electron-hole attraction), or `state-specific-cohsex` (that self-energy as the static COHSEX sum over the window). ferric compares neither state-specific model with another code. A non-default model is part of the solvent tag (`pcm[water,nonequilibrium,state-specific]`), and a BSE tier's solvent record carries `bse_model`.

A `preset` (`cis-sto3g`, `tda-b3lyp-svp`, `tda-pbe0-svp`, `tda-camb3lyp-svp`, `bse-tda-svp`, `bse-svp`, `rpa-svp`, `drpa-svp`, `delta-scf-hf-sto3g`, `delta-scf-b3lyp-svp`) fills method, functional, basis and auxbasis; explicit fields override it. `functional=None` runs CIS/TDHF on an RHF reference (G0W0@HF for `bse-tda` and `bse`); `cis`, `rpa` and `drpa` take no functional. `delta_scf_transition=(h, p)` promotes HOMO−h → LUMO+p (`delta-scf` only), and a mixed state within `delta_scf_collapse_eV` of the ground state is refused as collapsed. `delta-scf` uses no auxiliary basis.

## Cost

- **Cost:** UNMEASURED
- `estimate_cost()` returns `predicted=None` ("one SCF plus a `<method>` solve for `n_roots` roots per conformer"). The cost swings by orders of magnitude between presets (`cis-sto3g` for a smoke test, a range-separated hybrid in `def2-svp` for a real dye band) and with molecule size, and no timing has been recorded, so no number is claimed.

## Gates

- None applied by this tier. It consumes the poses it is given, or builds its own conformers (`conformers`, ETKDGv3 + MMFF94) when a candidate has none, so it does not call `require_passing_poses`.
- Its own guards: an unparseable SMILES or a failed embedding raises `ExcitedStateError`; a conformer whose ferric solve fails raises `ExcitedStateError` naming that conformer.
- It passes the SMILES' net formal charge to ferric and a multiplicity of 1, so it scores a closed-shell singlet at that charge; ferric refuses an odd electron count.
- `delta-scf` raises `ExcitedStateError` for an SCF that does not converge and for a mixed state that collapsed to the ground state.
- `delta-scf` raises `ExcitedStateError` before any SCF when the installed ferric's open-shell solver does not take `dm0` and `mom_reference`. ferric 0.1.0rc10 has neither on `run_uhf` and no `run_uks`. 0.1.0rc12 runs HF ΔSCF; its `run_uks` has no `mom_reference`, so DFT ΔSCF needs a later ferric. 0.1.0rc15, which uv.lock pins, takes both on both.

## Systematic floor

- **Floor (`lambda_max_nm`):** UNMEASURED
- **Floor (`E_max_eV`):** UNMEASURED
- **Floor (`f_max`):** UNMEASURED
- **Floor (`S1_eV`):** UNMEASURED
- **Floor (`f_S1`):** UNMEASURED
- **Measured for one calculation:** `lambda_max_nm` floor **31 nm** for `preset="tda-b3lyp-svp"`, `n_roots >= 12`, `solvent=` set (IEF-PCM, nonequilibrium response), `geometry_optimization="pbe-svp"`, `band="first"`, `f_bright=0.1`, uniform conformer weighting (`excited.CALIBRATED_FLOORS`). Measured 2026-12-16 against 29 measured (dye, solvent) pairs of 13 azo dyes (22–28 heavy atoms, 7 solvents) from the azo subset of the Joung et al. chromophore database (figshare 10.6084/m9.figshare.12045567.v3), ferric 0.1.0rc14: per dye, solvent-averaged, MAE 31.0 nm, mean signed error +6.7 nm, Spearman +0.60 (permutation p 0.017). It is in-sample and one chromophore family. Records and runner: `campaigns/azo_calib/`; replay: `python examples/azo_dye_demo.py`. Any other setting (the MMFF geometry: MAE 111 nm and no rank signal; the brightest-root band: MAE 60 nm) has no floor.
- Otherwise `systematic_floor` returns `None`: the calculation has not been compared against measured spectra, so its method-vs-experiment error is unmeasured. The lines above are the default tier's. The per-point SEM a record carries is conformer spread only, not a method error bar.
- Every method has the same status. A floor is measured per method tier (`method_tier()["id"]`): run the tier on the molecules with a measured absorption maximum, score `lambda_max_nm` (or `S1_eV` for `delta-scf`) against them with `excited_record.validate`, and record the MAE in `measurements.json` with its system, basis and source.

## Not licensed to claim

- An accuracy against experiment, except for the one calculation under Systematic floor, and for it only on azo dyes like the 13 it was measured on. The presets alone are starting points, not recommendations.
- A broadened band maximum. `lambda_max_nm` is a stick-spectrum reading (the brightest in-window root), with no vibronic or solvent broadening.
- A calibrated solution-phase number. By default conformers are vacuum ETKDG + MMFF, unweighted, with no ground-state relaxation beyond MMFF (`geometry_optimization="pbe-svp"` adds a vacuum PBE/def2-SVP relaxation, which matters for push-pull dyes: MMFF geometries put the bright band 100 to 150 nm off for some) and no excited-state geometry optimisation; `conformer_weighting="mmff-boltzmann"` (CLI `--conformer-weighting`, `--temperature-K`) weights them by exp(-(E-Emin)/kT) of their MMFF94 energies, and says what that is and is not: the label is the weighted mean over the conformers with a value, its standard error is that of a weighted mean (`sqrt(s_w^2 * sum w^2)`, reducing to the unweighted one for equal weights), and `n_eff = 1/sum w^2` is stored beside `n`, since a few dominant conformers are far fewer than `n` independent samples. The weights are MMFF94 vacuum energies of at most `n_conformers` RMS-pruned ETKDG conformers: a force-field ranking of a sample, not QM free energies of the full ensemble, so they are as good as the sampling and the force field, and it needs the conformers this tier embeds (poses from an upstream tier carry no MMFF energy, and it refuses rather than fall back to uniform). The weighting is part of the tier id (`+boltz[298.15K]`), so weighted and unweighted labels are never pooled; each of those moves an azo dye's band by tens of nm. `solvent=` (a ferric solvent name or dielectric constant) turns on IEF-PCM for the reference and, by default, the nonequilibrium IEF-PCM linear response of the solvent in the excitation (`solvent_response="equilibrium"` uses the static dielectric instead; a numeric solvent needs `solvent_optical_epsilon=`). It is on tda/casida/cis/rpa only, the solvent is part of the tier id so solvated and vacuum labels are never pooled, there is no state-specific relaxation; the optical dielectrics of named solvents are ferric's (n² from the Minnesota Solvent Descriptor Database).
- A ranking, except with the calibrated settings. Without a floor `funnel.cut(tier=...)` refuses it; with them the cut uses the 31 nm floor. On the 13 calibration dyes the pairs that floor separates are in the measured order 38 of 46 times, and the pairs it leaves unordered would have been right only 17 of 32 times (`examples/azo_dye_demo.py`).
- An oscillator strength or an absorption maximum from `delta-scf`, a state of non-HOMO→LUMO character from it, or solvent with it (an SCF in PCM equilibrates the solvent to each state, which is not vertical absorption, so `solvent=` is refused).
- A ΔSCF S1 of a molecule whose lowest singlet is not the promotion asked for: the transition is chosen by orbital index, not by state character.

## Evidence

- **Anchor:** `tests/test_excited.py::test_absorption_max_takes_the_brightest_root_in_the_window`
