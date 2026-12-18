# Retrospective active learning on measured absorption maxima

Does Smeltery's active-learning proposer (`smeltery.al_proposers.UncertaintyProposer`, a Tanimoto-kernel Gaussian
process on Morgan count fingerprints) find dyes that absorb near a target wavelength with fewer evaluations than
random selection? Here the "evaluation" is a lookup of the measured value, so the test costs no quantum chemistry
and isolates the acquisition strategy: if it cannot beat random with the lab's own numbers as the oracle, it will
not beat random with a noisier computed oracle.

## Protocol (written before the first run, 2026-12-17)

- **Data.** The Joung et al. chromophore database (figshare 10.6084/m9.figshare.12045567.v3,
  `DB for chromophore_Sci_Data_rev03.csv`, MD5 `565dbb010480d94e8bb41af1bfb75ea8`). It is not committed: its
  licence field is empty. `al_retro.py` reads it from `data_raw/` (git-ignored) and refuses a file with another MD5.
- **Pool.** Every chromophore measured in dichloromethane with an absorption maximum, canonicalised by RDKit,
  reports of one molecule averaged: 2445 molecules. Dichloromethane is the solvent with the most molecules and the
  solvent of the `azo-dyes` prebuilt. The pool is every chromophore family, not azo dyes only: the azo subset is 25
  dyes, too few for selection to matter.
- **Objective.** score = |lambda_max - 520 nm|, lower is better (the `azo-dyes` prebuilt's target).
- **Hit.** a molecule whose measured band is within 10 nm of 520 nm: 97 of the 2445 (4.0 %). Random selection
  expects 60 x 97 / 2445 = 2.4 hits in 60 evaluations.
- **Loop.** 15 iterations of a batch of 4 (60 evaluations); the first batch is the proposer's seeded random draw,
  identical in every arm of one seed, so the arms are paired. The proposer is used as shipped, including its
  2000-candidate subsample of the unscored pool per iteration.
- **Arms.** `random` (the proposer's own random baseline, the same code path), `ei` (expected improvement, xi 0)
  and `lcb` (lower confidence bound, kappa 1).
- **Oracles.**
  1. *exact*: the measured value.
  2. *calibrated-error*: the measured value plus a per-molecule error drawn once per seed from N(0, 39 nm), the SD
     whose mean absolute value is the excited-state tier's measured 31 nm floor. It stands in for scoring by the
     calibrated tier. The proposer sees the noisy score; hits are counted on the measured value. The error is
     Gaussian and independent between molecules, which the tier's error is not (it is chemistry-dependent), so this
     is a rough stand-in, not a simulation of the tier.
- **Seeds.** 30 (0-29).
- **Primary result.** For each oracle, the mean over seeds of hits found by `ei` minus hits found by `random`
  (paired by seed), with a 95 % bootstrap interval (10 000 resamples of seeds).
- **Win condition.** `ei` beats `random` on an oracle if that interval lies entirely above 0. The same is
  reported for `lcb`, as secondary. Also reported, not judged: the best measured offset found, and the number of
  evaluations to the first hit.
- **What a win would and would not show.** It would show that this proposer, on this objective and pool, uses its
  evaluations better than chance. It would not show the same for a pool of new molecules, for the real tier's
  correlated errors, or for a different objective.

## Running it

    .venv/bin/python campaigns/azo_al/al_retro.py --out campaigns/azo_al/results.json

## Results

(Filled in after the run; the protocol above is not edited after it.)
