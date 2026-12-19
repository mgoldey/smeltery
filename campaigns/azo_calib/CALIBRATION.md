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

(Filled in after the runs.)
