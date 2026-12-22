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

### CAM-B3LYP rescore (2026-12-22)

Run record: `campaigns/azo_al/live-calibrated/rescore/run/run-1e041e778aaf.json` (git-ignored; every root of both runs
is in `roots.csv` here). Shift **+42.8 nm**; MAE 54.4 nm before the shift, 36.1 nm after; leave-one-out floor
**37.5 nm**; slope of lab against computed 0.83 (95 % interval 0.47 to 1.19).

| Check | Value | Result |
|---|---|---|
| `constant_shift` | slope 0.83, interval 0.47 to 1.19 | PASS |
| `loo_stability` | 4.5 nm | PASS |
| `per_class` | charged styryl +71.7 nm | FAIL |
| `coverage` | 27 dyes | PASS |

Class mean residuals after the shift: aminoazobenzene -27.8 (8), azo-quinolone -7.7 (3), bodipy +67.3 (1, not
checked), charged styryl +71.7 (3), neutral styryl -5.0 (8), other +0.6 (4).

6. **Held.** The shift is +42.8 nm, positive and larger than B3LYP's -0.04 nm.
7. **Held.** The spread of class mean residuals is 99.5 nm (charged styryl to aminoazobenzene), against 132.9 nm.

Both CAM-B3LYP items held; the expectation as a whole stays refuted by B3LYP items 1, 2 and 5.

### What the loop found

The calibrated loop (2 iterations of 4, expected improvement) did not improve on the parent. By B3LYP its best pick,
`c001-3`, is 131.9 nm from the 520 nm target and the parent is 20.2 nm away. The CAM-B3LYP rescore gives:

| Dye | Band after the shift (nm) | From 520 nm (nm) |
|---|---|---|
| parent, `meo-btz-nme2` | 508.7 | 11.3 |
| `c001-3` | 443.8 | 76.2 |
| `c001-2` | 433.7 | 86.3 |
| `c000-3` | 431.3 | 88.7 |
| `c001-1` | 428.0 | 92.0 |

All four picks are BODIPY-type, and the one BODIPY reference is still 67 nm too blue after the shift. If the picks
share that error, `c001-3` lies near 511 nm, level with the parent.

The pool is a set of measured dyes, so the lab can settle it (looked up 2026-12-22, after the rescore; dichloromethane,
`joung_rev03.csv`):

| Dye | Lab band (nm) | From 520 nm (nm) | CAM-B3LYP after the shift, minus lab (nm) |
|---|---|---|---|
| parent, `meo-btz-nme2` | 506 | 14 | +3 |
| `c001-3` | 506 | 14 | -62 |
| `c001-2` | 511 | 9 | -77 |
| `c000-3` | 498 | 22 | -67 |
| `c001-1` | 488 | 32 | -60 |

So the loop did find a dye slightly closer to the target than the parent (`c001-2`, by 5 nm) and another level with it,
and the calibrated screen could not see it: it puts all four picks 60 to 77 nm too blue. The error is the calibration's,
one shift for every dye class, not the loop's.

### How far the band rule matters (exploratory, after the results were seen)

Two dyes looked wrong under CAM-B3LYP: `azoq-disulfo` moved redder than its B3LYP band while most dyes moved bluer, and
`pip-azo-cyano` came out 63 to 81 nm bluer than its three relatives. Neither is a failed calculation. The band is the
first root with f >= 0.1, and both dyes have a weak lowest root that sits on that threshold:

| Dye | Lowest root, B3LYP | Lowest root, CAM-B3LYP | What the rule read |
|---|---|---|---|
| `azoq-disulfo` | 523 nm, f = 0.09 | 469 nm, f = 0.11 | B3LYP: the second root, 440 nm. CAM-B3LYP: the lowest, 469 nm |
| `pip-azo-cyano` | 493 nm, f = 0.13 | 453 nm, f = 0.09 | B3LYP: the lowest, 493 nm. CAM-B3LYP: the second root, 385 nm |

Compared lowest root to lowest root, both dyes move bluer under CAM-B3LYP, as most do. `band_rule.py` refits both
methods from the stored roots under other rules:

| Rule | B3LYP shift / floor / spread (nm) | CAM-B3LYP shift / floor / spread (nm) | Parent / `c001-3` from 520 nm, CAM-B3LYP |
|---|---|---|---|
| first, f >= 0.05 | -5.2 / 50.6 / 139.8 | +40.3 / 40.2 / 108.0 | 14 / 79 |
| **first, f >= 0.10 (used)** | -0.0 / 49.1 / 132.9 | +42.8 / 37.5 / 99.5 | 11 / 76 |
| first, f >= 0.12 | -0.0 / 49.1 / 132.9 | +46.6 / 33.5 / 99.5 | 7 / 72 |
| first, f >= 0.20 | +5.1 / 47.6 / 124.6 | +48.0 / 34.9 / 94.6 | 6 / 71 |
| brightest | +21.7 / 41.9 / 105.3 | +69.4 / 28.8 / 74.7 | 73 / 50 |

- Items 6 and 7 hold under every rule tried.
- The floors do not: CAM-B3LYP's runs from 28.8 to 40.2 nm with the rule, so 37.5 nm is itself uncertain by several nm.
- The parent stays ahead of the picks for every threshold on the first root, but **not** with the brightest root. The
  parent's brightest root is its second (378 nm, f = 1.35; the first is 466 nm, f = 0.51), which puts it 73 nm from the
  target and `c001-3` 50 nm. So "no pick beats the parent" depends on reading the first bright root as the measured band.
  The parent's lab band (506 nm) agrees with its first root after the shift (509 nm), not its brightest (447 nm).

The recorded results keep the pre-registered rule.

## Adding BODIPY reference dyes: pre-registered expectation (written 2026-12-22, before the run)

One BODIPY dye was the whole class. `bodipy_references.csv` adds seven, making 8, as many as the two largest classes.
Chosen by structure from the same database, without computing them: a single dipyrrin-BF2 core with no fused ring, no
third pyrrole and no Cl, Br or I; measured in dichloromethane; at most 24 heavy atoms (the pool's memory cap); not
proposed by the loop, so no pick calibrates itself. That leaves these seven. Their lab bands (498 to 537 nm) were seen
while choosing. Both methods are run on all 34 dyes, nothing else changed.

Already known: lab minus computed (no shift) is +125 nm for the one BODIPY reference by B3LYP and +110 nm by
CAM-B3LYP, and +110 to +131 nm (B3LYP) and +103 to +120 nm (CAM-B3LYP) for the loop's BODIPYs.

8. All seven are too blue before any shift, by 90 to 150 nm with B3LYP and 80 to 140 nm with CAM-B3LYP.
9. `per_class` flags bodipy under both methods.
10. The common shift rises, to between +15 and +35 nm (B3LYP) and between +50 and +65 nm (CAM-B3LYP), and the
    aminoazobenzene residual becomes more negative than -37 nm (B3LYP). Adding a class with its own offset makes one
    common shift worse for the azo dyes.
11. With the common CAM-B3LYP shift the four picks still rank behind the parent. Shifting them instead by the mean
    lab-minus-computed of the 8 BODIPY references brings their mean absolute error against the lab below 15 nm.

If 9 to 11 hold, more reference dyes are not enough: the correction has to be fitted per class.
