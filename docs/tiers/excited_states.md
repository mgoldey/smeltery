# excited_states

`smeltery.excited.ExcitedStates`. A descriptor tier: singlet linear-response excited states per conformer through ferric (`run_tddft` for TDA/Casida/CIS/TDHF, `run_bse_tda` for G0W0-BSE), reduced to an absorption maximum and the lowest root. For dye and quencher campaigns (e.g. BHQ-type azo quenchers), validated against a collaborator's measured spectra. Each conformer is one per-pose sample, so a candidate's value is a conformer mean with its SEM.

## Computes

- **Quantity:** `lambda_max_nm`, unit `nm`: the absorption maximum, the brightest root whose wavelength lies in `window_nm` with `f >= f_bright`; `NaN` when no root in the window is bright enough (a molecule whose only low root is dark, like formaldehyde's n→π*).
- **Quantity:** `E_max_eV`, unit `eV`: that root's excitation energy.
- **Quantity:** `f_max`, unit `dimensionless`: that root's length-gauge oscillator strength.
- **Quantity:** `S1_eV`, unit `eV`: the lowest root, bright or not (a dark S1 below a bright S2 is common in azo dyes).
- **Quantity:** `f_S1`, unit `dimensionless`: the lowest root's oscillator strength.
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

A `preset` (`cis-sto3g`, `tda-b3lyp-svp`, `tda-pbe0-svp`, `tda-camb3lyp-svp`, `bse-tda-svp`) fills method, functional, basis and auxbasis; explicit fields override it. `functional=None` runs CIS/TDHF on an RHF reference; `method="bse-tda"` runs G0W0-BSE and takes no functional.

## Cost

- **Cost:** UNMEASURED
- `estimate_cost()` returns `predicted=None` ("one SCF plus a `<method>` solve for `n_roots` roots per conformer"). The cost swings by orders of magnitude between presets (`cis-sto3g` for a smoke test, a range-separated hybrid in `def2-svp` for a real dye band) and with molecule size, and no timing has been recorded, so no number is claimed.

## Gates

- None applied by this tier. It consumes the poses it is given, or builds its own conformers (`conformers`, ETKDGv3 + MMFF94) when a candidate has none, so it does not call `require_passing_poses`.
- Its own guards: an unparseable SMILES or a failed embedding raises `ExcitedStateError`; a conformer whose ferric solve fails raises `ExcitedStateError` naming that conformer.
- It passes the SMILES' net formal charge to ferric and a multiplicity of 1, so it scores a closed-shell singlet at that charge; ferric refuses an odd electron count.

## Systematic floor

- **Floor (`lambda_max_nm`):** UNMEASURED
- **Floor (`E_max_eV`):** UNMEASURED
- **Floor (`f_max`):** UNMEASURED
- **Floor (`S1_eV`):** UNMEASURED
- **Floor (`f_S1`):** UNMEASURED
- `systematic_floor` returns `None` for every quantity: the tier has not been compared against measured spectra, so its method-vs-experiment error is unmeasured. The per-point SEM a record carries is conformer spread only, not a method error bar.

## Not licensed to claim

- An accuracy against experiment. No preset here has been compared against a measured absorption maximum; the presets are starting points, not recommendations.
- A broadened band maximum. `lambda_max_nm` is a stick-spectrum reading (the brightest in-window root), with no vibronic or solvent broadening.
- A calibrated solution-phase number. By default conformers are vacuum ETKDG + MMFF, unweighted, with no excited-state geometry optimisation; each of those moves an azo dye's band by tens of nm. `solvent=` (a ferric solvent name or dielectric constant) turns on IEF-PCM for the reference and, by default, the nonequilibrium IEF-PCM linear response of the solvent in the excitation (`solvent_response="equilibrium"` uses the static dielectric instead; a numeric solvent needs `solvent_optical_epsilon=`). It is on tda/casida only, the solvent is part of the tier id so solvated and vacuum labels are never pooled, there is no state-specific relaxation; the optical dielectrics of named solvents are ferric's (n² from the Minnesota Solvent Descriptor Database).
- A ranking. It is a descriptor with no floor, so `funnel.cut(tier=...)` refuses it.

## Evidence

- **Anchor:** `tests/test_excited.py::test_absorption_max_takes_the_brightest_root_in_the_window`
