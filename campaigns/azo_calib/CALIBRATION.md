# Calibrating the azo screen in the pipeline: pre-registered expectation

The `azo-dyes` pipeline (`src/smeltery/prebuilt/azo-dyes/pipeline.toml`) now has a `[calibration]` step
(`smeltery.excited_calibration`). It computes 27 reference dyes that are not candidates with the screen's own
method (TDA-B3LYP/def2-SVP, IEF-PCM dichloromethane, PBE/def2-SVP geometry), adds the mean lab-minus-computed shift
to every band, uses the leave-one-out error of the shifted bands as the floor, and records four pass/fail checks:
`constant_shift` (the slope of lab against computed has a 95 % interval containing 1), `loo_stability` (no dye
moves the shift by more than 5 nm), `per_class` (no class's mean residual is beyond two standard errors) and
`coverage` (at least 5 dyes).

Then the same pipeline is copied with one setting changed, `excited_states.preset = "tda-camb3lyp-svp"`, and run on
the top 4 candidates: the "rescore the best with a better method" step, which recalibrates itself because the
reference dyes are recomputed with the new method.

## What was already seen (written 2026-12-19, before the run)

16 of the 27 reference dyes were computed by the live active-learning loop (`campaigns/azo_al/live`), so their
B3LYP bands were known when this was written. Fitting those 16 alone gives a shift of +15.4 nm, a leave-one-out
floor of 52.6 nm, `constant_shift` PASS (slope 1.07, interval 0.19 to 1.95), `loo_stability` FAIL (10.7 nm) and
`per_class` FAIL (charged styryl dyes, mean residual +80 nm). Nothing else was seen: not the 3 azo-quinolones, not
the 8 aminoazobenzenes, and no CAM-B3LYP value.

## Expectation (B3LYP, all 27 dyes)

1. The shift is positive, between +5 and +30 nm (B3LYP puts push-pull bands too blue).
2. The charged styryl class is flagged by `per_class`; the two azo classes are not.
3. `loo_stability` fails (the pyridinium phenolate, 176 nm off, moves the shift by more than 5 nm on its own).
4. The leave-one-out floor is larger than the tier's 31 nm azo floor: a single constant over every chromophore class
   is a worse correction than an azo-only one. This is the result the checks exist to catch.
5. The azo-only subset of the residuals (11 dyes) has a mean absolute error after the shift below 31 nm.

## Expectation (CAM-B3LYP rescore)

6. CAM-B3LYP's shift is positive and larger than B3LYP's: a range-separated hybrid puts charge-transfer bands
   further blue.
7. The classes sit closer together with CAM-B3LYP: the spread of class mean residuals (largest minus smallest, over
   classes with 2 or more dyes) is smaller than with B3LYP.

Refuted if any numbered item fails. Each is reported as held or failed below, without changing the protocol.

## Results

### B3LYP, all 27 dyes (2026-12-20)

Run record: `src/smeltery/prebuilt/azo-dyes/run/run-2061e556bebb.json` (the azo-dyes example, rebuilt from the
same stage store). Shift **-0.04 nm**; MAE 47.3 nm before and after the shift; leave-one-out floor **49.1 nm**;
slope of lab against computed 0.60 (95 % interval 0.15 to 1.04).

| Check | Value | Result |
|---|---|---|
| `constant_shift` | slope 0.60, interval 0.15 to 1.04 | PASS |
| `loo_stability` | 6.8 nm (pyridinium phenolate) | FAIL |
| `per_class` | aminoazobenzene -37.2 nm, charged styryl +95.7 nm | FAIL |
| `coverage` | 27 dyes | PASS |

Class mean residuals (lab minus computed, after the shift): aminoazobenzene -37.2 (8), azo-quinolone +16.6 (3),
bodipy +125.2 (1, not checked), charged styryl +95.7 (3), neutral styryl -15.5 (8), other -10.1 (4).

1. **Failed.** The shift is -0.04 nm, not between +5 and +30 nm. The 16 dyes seen beforehand gave +15.4 nm; the 8
   aminoazobenzenes, which B3LYP puts too red (mean -37 nm), cancel it. The four piperidinyl azo dyes are the
   largest part of that: -63 to -84 nm each, while the four julolidinyl ones are within -21 to +37 nm.
2. **Failed.** The charged styryls are flagged as predicted, but so are the aminoazobenzenes; only the
   azo-quinolones pass.
3. **Held.** `loo_stability` fails at 6.8 nm, and the dye that moves the shift most is the pyridinium phenolate
   (176 nm off).
4. **Held.** The floor is 49.1 nm, larger than the 31 nm azo-only floor.
5. **Failed.** The 11 azo dyes have an MAE of 42.8 nm after the shift, not below 31 nm. The aminoazobenzene class
   is what makes it so.

Three of the five B3LYP items failed, so the expectation is refuted. What the checks say about the screen: a single
constant over these six classes is not a usable correction for this method (the shift is zero and the floor is
49 nm), and the azo class the candidates belong to is itself biased by -37 nm. In the azo-dyes example this makes
keep = 5 UNRANKED (the +44 nm sulfo-quinolone now ties with the parent) and adds 37 nm of uncertainty to the five
candidates nearest an aminoazobenzene; its pipeline.toml hypothesis, written for the 31 nm floor, is recorded as
refuted.

### CAM-B3LYP rescore

(Items 6 and 7: filled in when `campaigns/azo_al/calibrated_loop.sh` finishes.)
