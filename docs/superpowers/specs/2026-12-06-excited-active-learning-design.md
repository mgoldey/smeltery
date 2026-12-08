# Excited-state active learning: tier, result record, and a GP proposer (proof of concept)

Date: 2026-12-06. Status: proof of concept, requested by the user.

## Why

The near-term campaign is excited states of dyes and dark quenchers (BHQ-type azo chromophores), chosen by an
active-learning loop and validated against a collaborator's measured absorption spectra. Smeltery has the AL loop
(`smeltery.al`, [active-learning.md](../../active-learning.md)) and the generators (`smeltery.generate`), but no
excited-state code and no proposer behind the `Proposer` boundary. ferric has `run_tddft` and `run_bse_tda`. This
adds the plumbing (a tier + a result record) and a worked proposer, keeping every existing discipline.

## Plumbing

### The excited-state tier — `smeltery.excited.ExcitedStates`

A registered tier ([tiers/excited_states.md](../../tiers/excited_states.md)) wrapping `ferric.run_tddft`
(TDA/Casida/CIS/TDHF) and `ferric.run_bse_tda` (G0W0-BSE). Per candidate and per conformer it takes the lowest
`n_roots` singlet excitations and reduces each conformer's stick spectrum to five scalars, each a declared `per_pose`
quantity: `lambda_max_nm` (the **absorption max**: the brightest root in `window_nm` with `f >= f_bright`, NaN when
none — the rule is recorded with the value), `E_max_eV`, `f_max`, `S1_eV`, `f_S1`. A conformer is one `per_pose`
sample, so a candidate's value is a conformer **mean with a SEM** — the per-point noise the surrogate reads. The
method **tier** (`method_tier()`: method, functional, basis, auxbasis, n_roots) is the level a label was computed at,
so labels from different levels are never pooled.

`systematic_floor` is `None` for every quantity: unmeasured until compared against lab spectra. The SEM is conformer
spread only, not a method error bar. Conformers are ETKDG+MMFF in vacuum, unweighted — the known limits, stated
(`Not licensed to claim`), not hidden.

### The result record — `smeltery.excited_record`

One `smeltery.excited/1` JSON record **per molecule, shaped for a model, not a human**: a fixed key set (an unknown
value is `null`, never a missing key or `"NaN"`), aligned per-conformer excitation arrays, per-quantity
`{mean, sem, n}` labels, a **`prediction` slot** (the model's call *before* the calculation, write-once so it can
never be fit to the label), a **`measured` slot** for the collaborator's lab value (with solvent and source), the
method tier, and provenance. `results_block` converts records to the `results` shape the loop and `arm_metrics`
read; `validate` scores computed and predicted against the measured value, per method tier (signed error, MAE,
Spearman).

### Threading `--quantity`

`al._scores_for` and `core_record.arm_metrics` hardwired `paired_ddE`. Both now take a `quantity` (and
`arm_metrics` a `direction`, since "better" for an absorption maximum depends on the campaign). `al.run_loop` and
`smeltery al run --quantity` thread it, so a dye campaign ranks on `lambda_max_nm`. Default stays `paired_ddE`;
`quantity_direction` refuses to guess a direction it does not know. Every existing record is byte-for-byte unchanged.

## The training loop — `smeltery.propose`

A worked proposer behind the existing `al.Proposer` boundary, swappable by design:

1. **Enumerate** candidates off the parent (`generate.enumerate.enumerate_with_report`), filter to a **congeneric
   pool** (`congeneric.congeneric_pool`: shares the parent's Bemis-Murcko scaffold, or an MCS covering ≥60% of the
   parent — the only set where relative descriptors and paired scores compare). Drops are reported, not silent.
2. **Fit a Gaussian process** (`gp.GaussianProcess`, pure numpy) on **Morgan fingerprints + the relative descriptors
   of `generate.substitution`**, kernel = Tanimoto × RBF, with **per-point noise `sem^2`** (a floor keeps a
   single-conformer or zero-SEM point positive-definite). Heteroscedastic noise is the reason the records carry a
   SEM: a loosely-measured point pulls the posterior less.
3. **Select a batch by expected improvement** (`acquisition`) over the best score so far, made a batch by **greedy
   fingerprint-distance diversity** so EI does not return k near-duplicates, kept away from everything already
   scored.

**Swappability (the GNN path):** the surrogate is injected (`GPProposer(surrogate=...)`) behind the narrow
`base.Surrogate` protocol (`fit(F, D, y, sem)` / `predict(F, D) -> (mean, sd)`). An equivariant GNN implements the
same two methods and drops in without touching the loop; `compare_surrogates` scores two surrogates leave-one-out on
the same history — the head-to-head the design calls for. `GPProposer.predict_record` emits the posterior for the
record's `prediction` slot.

## What this does not do

- No excited-state **funnel stage**: the tier is registered but `wired=False` (`smeltery run` has no excited-state
  stage), and the loop's scoring screen still produces `paired_ddE` on the fake engine. Wiring an excited-state
  campaign config end to end is the next step; the pieces (tier, record, `--quantity`, proposer) are in place.
- No accuracy claim for any preset, no solvent model, no excited-state geometry optimisation, no Boltzmann weighting.
- No new dependency: the GP is numpy, the proposer is RDKit + numpy.

## Tests

`tests/test_excited.py` (the tier on the `cis-sto3g` smoke preset + the record shape and reductions, with the
spectrum-reduction and record-shape parts running without ferric) and `tests/test_propose.py` (features, kernel,
GP interpolation and per-point noise, EI, diversity, congeneric filter, the proposer end to end and the surrogate
swap — all pure, no QM). `tests/test_active_learning.py` gains `--quantity` threading; `tests/test_core_record.py`
and `tests/test_excited.py` cover `arm_metrics(quantity=, direction=)`. The tier is accounted for in the golden-path
plan (`tests/golden_path.py`) and the docs/registry tests.
