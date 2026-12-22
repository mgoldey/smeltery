# Does the active-learning loop earn its keep? A pre-registered confirmation

`README.md` in this folder showed that Smeltery's proposer finds about six times the hits random selection does, on
one task: dyes near 520 nm in dichloromethane. Its write-up left four objections open. This benchmark is built to
answer them, and its protocol is fixed here, in git, before any confirmatory run.

| Objection | What answers it here |
|---|---|
| Random is a weak baseline: any sensible strategy beats it. | Two non-active baselines a chemist would actually use: similarity search around the best dyes so far, and a one-shot model trained once on a random set. |
| It wins by exploiting families of near-identical analogues. | Every task is also run on a pool with one molecule per family. |
| The error oracle was independent between molecules; the QC tier's error is not. | The noisy oracle's error is correlated through chemistry. |
| One target in one solvent, already looked at. | Three targets in three solvents that nothing has been run on, with new seeds. |

## Protocol (fixed 2026-12-18, before the confirmation stage ran)

**Data.** The Joung et al. chromophore database, as in `README.md` (MD5 `565dbb010480d94e8bb41af1bfb75ea8`, not
committed). For each solvent, every molecule with a measured absorption maximum, canonicalised by RDKit, with the
reports of one molecule averaged.

**Stages.**
- *develop*: dichloromethane, seeds 100-109. It is the solvent `al_retro.py` already ran on, and was used to debug
  this script. Its result is reported but is not evidence.
- *confirm*: acetonitrile (1816 molecules), toluene (1384) and methanol (1198), seeds 1000-1019. No run of any kind
  had been made on these solvents or seeds when this protocol was committed. The pool sizes and hit counts below are
  the only things looked at.

**The pools**, the only thing looked at for the confirm stage before this protocol was committed. Random selection
expects 60 x hits / molecules in 60 evaluations, so 0.6 to 3.6 hits depending on the task.

| solvent | pool | molecules | hits at 450 / 520 / 600 nm |
|---|---|---|---|
| acetonitrile | full | 1816 | 85 / 56 / 28 |
| acetonitrile | dedup | 837 | 34 / 28 / 14 |
| toluene | full | 1384 | 75 / 62 / 31 |
| toluene | dedup | 579 | 35 / 25 / 13 |
| methanol | full | 1198 | 54 / 49 / 24 |
| methanol | dedup | 574 | 29 / 30 / 12 |
| dichloromethane (develop) | full | 2445 | 115 / 97 / 41 |
| dichloromethane (develop) | dedup | 930 | 47 / 41 / 17 |

**What was seen before the protocol was fixed.** One develop seed (100) was run to debug and time the script. In it,
`similarity` matched `ei` on the dedup pool. Nothing in this protocol was changed after that run.

**Tasks.** Each solvent x target (450, 520 and 600 nm) x pool is one task, so the confirm stage has 18.
- *full* pool: every molecule.
- *dedup* pool: one molecule per family. Families are Butina clusters at Tanimoto >= 0.6 on Morgan radius-2 bits
  (2048), and each family's centroid is kept.
- *Hit:* a molecule whose measured band is within 10 nm of the target.

**Oracles.** What the loop is shown. Hits are always counted on the measured value.
- *exact*: |measured - target|.
- *correlated-error*: |measured + e - target|, where e is drawn once per task and seed and shared by every arm.
  - e is a Gaussian field with total sd 38.9 nm. That is the sd whose mean absolute value is the calibrated tier's
    31 nm floor.
  - 70 % of its variance follows the Tanimoto kernel of the proposer's own fingerprints: molecules of one family
    share most of their error, as a QC method's do. The other 30 % is independent.
  - This is a model of the tier's error, chosen before the run. It is not the tier's measured error structure;
    13 calibration dyes are too few to estimate that.

**Arms.** Every arm spends 60 evaluations, in batches of 4. Every arm's first batch is the same seeded random draw.
- `random`: the proposer's own random baseline.
- `similarity`: each batch is the 4 unscored molecules most similar (count Tanimoto) to any of the 3 best-scored so
  far. No model.
- `passive`: 20 random evaluations, then the GP trained on them picks the remaining 40 at once by predicted mean.
  The same model as `ei`, without the feedback loop.
- `greedy`: sequential GP picks by predicted mean (LCB with kappa 0). Reported, not judged. It separates the value
  of feedback from the value of uncertainty.
- `ei`: the shipped proposer with expected improvement (xi 0). This is the arm under test.

`smeltery.al_proposers.UncertaintyProposer` is used as shipped, including its 2000-candidate subsample. The only
change is that `featurize` is memoised. It is a pure function, so no proposal changes.

**Primary hypothesis.** In the hardest setting (*dedup* pool, *correlated-error* oracle, the 9 confirm tasks), `ei`
finds more hits in 60 evaluations than each of `random`, `similarity` and `passive`.
- *Test:* the effect is the mean over tasks and seeds of the paired hit difference, ei minus baseline, paired by
  task and seed. The one-sided p-value comes from 10 000 bootstrap resamples of seeds within each task.
- *Correction:* Holm across the three baselines, at alpha 0.05.
- *Confirmed* if all three comparisons reject. *Partly confirmed* if one or two do: the result then says which
  baselines active learning beats. *Refuted* if none does.

**Reported, not judged:**
- the three other settings (full and dedup pools x exact and correlated-error oracles);
- each task on its own;
- `ei` vs `greedy`;
- the number of distinct Murcko scaffolds among the hits (whether a win is one family found repeatedly);
- the best measured offset found, and the evaluations to the first hit.

**What a confirmation would show, and what it would not.**
- *It would show:* that the shipped loop's sequential, uncertainty-aware choices find dyes with a measured band near
  a target better than the alternatives a chemist would otherwise use. This would hold:
  - across held-out solvents and targets;
  - without leaning on analogue families;
  - with scoring error the size and kind of the tier's.
- *It would not show:*
  - the same for new molecules outside a measured library;
  - the same for the tier's real error structure, as opposed to the model of it above;
  - the same for objectives other than "near a target wavelength".

  The live loop (`README.md`, "The live loop") is the end-to-end run with the real tier.

## Running it

    .venv/bin/python campaigns/azo_al/al_proof.py --stage develop --out campaigns/azo_al/proof_develop.json
    .venv/bin/python campaigns/azo_al/al_proof.py --stage confirm --out campaigns/azo_al/proof_confirm.json

## Results

Run 2026-12-18; the confirm stage took 168 minutes on 4 cores. Summaries (no structures) are in
`proof_confirm_summary.json` and `proof_develop_summary.json`; the per-run files name picked molecules from the
unlicensed database and are not committed.

**Verdict: confirmed.** In the primary setting (*dedup* pool, *correlated-error* oracle, 9 confirm tasks x 20 seeds),
`ei` finds more hits than all three baselines. Every one-sided p-value is at the bootstrap's floor (< 0.0002), so
all three Holm comparisons reject at 0.05.

| ei minus | mean hits | 95 % CI | p (one-sided) | tasks where ei is ahead |
|---|---|---|---|---|
| `random` | +3.41 | 3.03 to 3.77 | < 0.0002 | 9 of 9 |
| `similarity` | +2.57 | 2.19 to 2.96 | < 0.0002 | 8 of 9 |
| `passive` | +1.29 | 0.86 to 1.73 | < 0.0002 | 5 of 9 |
| `greedy` (not judged) | +0.06 | -0.29 to 0.42 | 0.39 | 3 of 9 |

**Every setting.** Mean hits in 60 evaluations, then mean distinct Murcko scaffolds among them.

| setting | random | similarity | passive | greedy | ei |
|---|---|---|---|---|---|
| dedup / correlated-error (primary) | 2.42 / 2.35 | 3.25 / 2.81 | 4.53 / 3.84 | 5.77 / 4.76 | **5.82 / 4.98** |
| dedup / exact | 2.42 / 2.35 | 3.69 / 3.04 | 5.07 / 4.21 | 6.52 / 5.48 | **7.05 / 5.86** |
| full / correlated-error | 2.17 / 2.11 | 4.53 / 2.98 | 5.26 / 3.24 | 6.53 / 4.09 | **7.28 / 5.06** |
| full / exact | 2.17 / 2.11 | 5.28 / 3.29 | 6.16 / 3.75 | 8.72 / 5.56 | **9.74 / 6.38** |

`ei` leads every baseline in every setting, with every 95 % interval above zero. In the primary setting its
median evaluations to the first hit is 14, against 18.5 to 20 for `random`, `similarity` and `passive`; 3 of its
180 runs found no hit, against 21, 15 and 7.

**The develop stage agrees.** Dichloromethane, 10 seeds, primary setting: `ei` minus `random` +3.63, `similarity`
+2.67, `passive` +1.37 (p 0.002), `greedy` -0.37. The single smoke seed in which `similarity` matched `ei` was not
representative.

**What the result does and does not say.**
- *The feedback loop matters.* `passive` is the same model given one training set and no feedback, and `ei` beats it
  by 1.3 hits (28 %) on one-per-family pools under correlated error.
- *The win is not one family found again and again.* On the dedup pool `ei` hits nearly 5 distinct scaffolds, against
  2.8 for similarity search.
- *Uncertainty adds little here.* Against `greedy`, the same loop picking by predicted mean alone, `ei` is level in
  the primary setting (+0.06, p 0.39). Its lead over `greedy` is significant only on the full pool or the exact
  oracle (+0.5 to +1.0 hits). What this benchmark confirms is the sequential model-guided loop; it does not show that
  expected improvement beats exploitation once scoring error is correlated.
- *The lead is at 520 and 600 nm, not 450.* At 450 nm, where hits are most common, `ei` is behind `passive` on all
  three confirm solvents in the primary setting (-0.4 to -0.7 hits) and within 0.7 of `similarity`. The pooled test
  was fixed in advance and is the verdict; the per-task pattern is reported because a user aiming at a crowded region
  of the spectrum should not expect the same gain.
- The limits stated before the run still hold: a measured library, a modelled error, a near-target objective. The
  live loop with the real tier (`README.md`) is the separate end-to-end test.
