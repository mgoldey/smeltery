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

Run 2026-12-17, `results.json` (every run, per seed and arm). Pool 2445 molecules, 97 hits; random selection
expects 2.4 hits in 60 evaluations. Means over 30 seeds:

| oracle | arm | hits | best measured offset (nm) | median evaluations to first hit | seeds with no hit |
|---|---|---|---|---|---|
| exact | random | 2.70 | 3.2 | 15 | 1 |
| exact | ei | 17.10 | 0.03 | 8 | 0 |
| exact | lcb | 16.57 | 0.17 | 8.5 | 0 |
| calibrated-error | random | 2.70 | 3.2 | 15 | 1 |
| calibrated-error | ei | 12.27 | 0.07 | 10 | 0 |
| calibrated-error | lcb | 12.63 | 0.13 | 12 | 0 |

Paired by seed, hits minus random's (95 % bootstrap interval):

| oracle | ei - random | lcb - random |
|---|---|---|
| exact | +14.4 (13.3 to 15.4) | +13.9 (12.4 to 15.3) |
| calibrated-error | +9.6 (8.5 to 10.6) | +9.9 (8.7 to 11.2) |

**By the pre-registered condition, `ei` beats `random` on both oracles** (each interval lies above 0), and so does
`lcb`. With the measured values as the oracle the proposer finds about six times the hits random selection does; with
an error the size of the tier's floor added, about four and a half times.

What this does not settle, beyond the limits in the protocol:

- Why it wins was not examined. A likely part is that the pool holds families of close analogues (a hit's neighbours
  in fingerprint space are often hits too), which is what a Tanimoto GP exploits; a pool of more diverse molecules,
  or of new designs, would give less to exploit. Hits were not broken down by scaffold.
- The *calibrated-error* oracle's error is independent between molecules. The tier's error is correlated within a
  chemical family, which can mislead a fingerprint model in a way independent noise cannot; this result does not
  bound that.
- The first run of seed 0 (`ei`, exact) was seen before the full run, while timing it; nothing in the protocol was
  changed after it. The Tanimoto kernel was rewritten for speed before the full run, giving bit-identical values
  (`tests/test_al_proposers.py`); seed 0 gave the same 19 hits before and after.

## The live loop (written before it ran, 2026-12-17)

The retrospective comparison above swaps the QC screen for a table lookup. The live loop puts the screen back:
`smeltery al run` proposes from the Joung pool, the calibrated excited-state tier scores each proposal, and the GP
learns from those computed scores, not from the lab values.

- **Pool:** the 507 Joung dyes measured in dichloromethane with at most 24 heavy atoms, the reference excluded
  (`data_raw/live_pool.smi`, built from the CSV, not committed). The size cap is memory: a TDA-PCM solve on 28 heavy
  atoms needs about 8.3 GB, more than this machine has free beside other work. 11 of the 507 have a lab band within
  10 nm of 520 nm. Most of the pool is not azo, so most proposals are outside the 13 dyes the 31 nm floor was
  measured on: the floor is a hope there, not a measurement.
- **Screen:** exactly the azo-dyes prebuilt's tier: TDA-B3LYP/def2-SVP, IEF-PCM dichloromethane, one PBE/def2-SVP
  geometry, 12 roots, the first root with f >= 0.1, conformer seed 7. The reference is that prebuilt's parent
  (meo-btz-nme2, lab band 506 nm). Both use one stage store (`.cache/stages`), so a dye either computes is computed
  once.
- **Loop:** expected improvement on |lambda_max - 520 nm|, seed 0, 4 iterations of 4. Iteration 0 is the proposer's
  cold start, a seeded random draw; iterations 1 to 3 are chosen by the GP.

**Expectation, and what would refute it.** The GP's batches (iterations 1 to 3) have a smaller median computed
|lambda_max - 520| than the cold-start batch. Refuted if they do not. Checked afterwards against the lab: how many of
the 16 picks have a lab band within 31 nm of 520 (25 of the 507 do, so a random 16 hold 0.8 on average).

**What it can and cannot show.** It shows the loop working end to end on real chemistry: proposals, QC scoring,
GP updates, attestation records. One run of 16 dyes cannot show that the loop beats random; the retrospective
comparison is the evidence for that. Picks that the screen scores near 520 but the lab puts far away are the
screen's error, not the loop's.

### Result (2026-12-18)

The loop ran its 4 iterations (16 dyes plus the reference) without a failed molecule. It was paused once in
iteration 2 and resumed from the stage store; only the one dye in flight was recomputed.

| iteration | chosen by | median computed \|lambda - 520\| (nm) | best computed (nm) | lab bands of the 4 picks (nm) |
|---|---|---|---|---|
| 0 | cold start (random) | 141 | 439 | 385, **515**, 472, 348 |
| 1 | GP | 120 | 453 | 383, 396, 373, 428 |
| 2 | GP | 113 | 435 | 337, 595, 395, 332 |
| 3 | GP | 68 | 500 | **513**, 415, 556, 389 |

**Expectation: held.** Each GP batch has a smaller median computed offset than the cold start, and the offset falls
every iteration (141, 120, 113, 68 nm). The GP's 12 picks together have a median of 104 nm.

**Against the lab:** 2 of the 16 picks have a lab band within 31 nm of 520, against 0.8 for a random 16. One came
from the random cold start (a BODIPY, 515 nm); the other is a GP pick in iteration 3 (a dimethylamino-styryl
pyridinium, 513 nm, which is also within 10 nm). Two picks are too few to call this better than random; that was
said before it ran.

**The screen's error, not the loop's, is the limit.** On these 16 mostly non-azo dyes the tier's median error
against the lab is 40 nm (mean 50), above the 31 nm floor measured on azo dyes. Two misses dominate: the BODIPY,
computed 125 nm too blue, which the GP therefore treated as a miss; and a pyridinium phenolate merocyanine, lab
595 nm, computed 176 nm too blue. Both are classes where TDA-B3LYP with implicit solvent is known to struggle. The
errors run both ways (9 of 16 computed too blue, 7 too red), but the four largest blue errors (54 to 176 nm) are on
the reddest dyes, so a dye the lab puts near or past 520 tends to look like a miss to the loop.
