# Pipelines: start one, change it, chain it

A smeltery pipeline is one `pipeline.toml` and the files it reads. It is the unit you copy, edit, run, and hand to
someone else: `smeltery run` runs it, Bench edits it, `smeltery al run --config` steers an active-learning loop with
it, and `smeltery new` makes a new one from it. This page follows one pipeline, `azo-dyes`, through all four.

## Start: copy one that works

```bash
smeltery new --list                       # the prebuilts, their verdict, and what re-running each needs
smeltery new my-dyes --from azo-dyes      # pipeline.toml + reference.csv, no old run
smeltery run my-dyes/pipeline.toml --plan # checks it and prints its digest; computes nothing
```

`--from` takes a prebuilt's name, a pipeline folder, a `.toml`, or a finished run's folder (the config it ran). The
copy keeps the source's comments: they are the pipeline's documentation. In Bench, **Start here > Copy a working
pipeline** does the same.

## Change it: one setting, the candidates, the method

```bash
smeltery new red-dyes --from azo-dyes --set excited_states.target_nm=600   # quench a red emitter instead
smeltery new fewer --from azo-dyes --drop sulfo-quin-meo --add mine="CCN(CC)c1ccc(N=Nc2ccc(C#N)cc2)cc1"
smeltery new cam --from azo-dyes --set excited_states.preset=tda-camb3lyp-svp
```

`--set KEY=VALUE` takes any dotted key `smeltery methods` lists; the value is read as TOML (`600`, `true`, `"x"`).
Every edit is made in the text, so nothing else in the file moves, and the result is checked as `smeltery run`
checks it before it is written. If it would not run, nothing is written and the reason is printed.

## Run it: keep what it computes

```bash
smeltery run my-dyes/pipeline.toml --out my-dyes/run --stage-cache .cache/stages
```

Pass `--stage-cache DIR` (or set `SMELTERY_STAGE_CACHE`) on every dye run you start from a terminal. Each dye is stored
as soon as it is computed, so a run that is interrupted, or fails on one dye, keeps the finished ones and continues
from there when you repeat the command. **Without it nothing is kept until the whole run finishes**, and an interrupted
run starts again from the first dye. Runs launched from Bench always have a store.

With a store, a changed pipeline recomputes only what the change touches: a new target or cut reuses every band and
takes seconds; a new method reuses every optimized geometry and recomputes only the excited states.

A copy of `azo-dyes` computes 35 dyes, not eight: the 27 reference dyes of its `[calibration]` step go through the same
geometry optimization and spectrum as the candidates. Expect 14 to 26 hours. That is an estimate, not a measured run:
35 times the median times in `campaigns/azo_calib/data/calib2.jsonl` (20 min per optimization, over the seven dyes with
a recorded time, and 4 min per spectrum) for the low end, and 35 times 45 min per dye for the high end. One solve needs
up to about 9 GB; if ferric refuses its default budget and the machine has the memory, set `FERRIC_MEM_BUDGET_GB`. The
finished run that ships with the example was made with ferric 0.1.0rc14; the example has not been recomputed in full on
a later ferric. To see results without computing anything, open that run: `smeltery bench --demo --open`.

## Calibrate it against the lab

An excited-state pipeline can carry a `[calibration]` step (`smeltery.excited_calibration`):

```toml
[calibration]
reference = "reference.csv"   # name,smiles,lambda_max_nm[,class][,measured_in][,source]
max_loo_spread_nm = 5.0
min_references = 5
```

The reference dyes are measured in the lab and are not candidates (a dye on both lists is refused: calibrating on
it and then ranking it is circular). The run computes them with the pipeline's own method, adds the mean
lab-minus-computed shift to every candidate's band, uses the leave-one-out error of the shifted bands as the floor
the cut works with, and records four pass/fail checks:

| check | passes when | if it fails |
|---|---|---|
| `constant_shift` | the slope of lab against computed has a 95 % interval containing 1 | the error grows with the band; a constant under-corrects one end |
| `loo_stability` | no one dye moves the shift by more than `max_loo_spread_nm` | the shift rests on an outlier |
| `per_class` | each class's mean residual after the shift is within two standard errors of 0 | the class is added to the uncertainty of the candidates nearest it |
| `coverage` | at least `min_references` dyes | too few to trust |

A failed check does not stop the run. It is printed with the result and kept in the run record
(`results.calibration`), and a flagged class reaches the cut as a wider error bar on the candidates whose nearest
reference dye (Morgan Tanimoto) is in it. Each candidate's nearest reference dye and its similarity are recorded,
so a candidate the reference set does not resemble is visible.

The calibration belongs to the method: change `excited_states.preset` and the reference dyes are recomputed with the
new method, giving that method's own shift, floor and checks.

## Chain it: active learning, then a better method on the best

```bash
# 1. a loop over a pool of 507 dyes, steered by the calibrated pipeline: its method, target, parent, calibration
smeltery al run --loop azo-calibrated --config azo-dyes/pipeline.toml \
    --pool pool.smi --acquisition ei --iterations 2 --batch 4 --stage-cache .cache/stages --out loop

# 2. its best 4, rescored by a better method in a copy of the same pipeline
smeltery new rescore --from azo-dyes --candidates-from loop --top 4 \
    --set excited_states.preset=tda-camb3lyp-svp
smeltery run rescore/pipeline.toml --out rescore/run --stage-cache .cache/stages
```

With `--config`, the loop calibrates first: it labels the reference dyes (from the stage store when they are there),
fits the shift, writes `loop/calibration.json`, takes the reference dyes out of the pool, and then approaches
`target_nm - shift` on the computed band, which is the target on the calibrated one. `--candidates-from` reads a
loop's manifest or a run's record, best first, and keeps the pipeline's parent.

`campaigns/azo_al/calibrated_loop.sh` runs both steps on the Joung pool. The pre-registered expectation for the
calibration and the rescore, and what came of it, is `campaigns/azo_calib/CALIBRATION.md`. In short:

| | B3LYP | CAM-B3LYP |
|---|---|---|
| shift | -0.04 nm | +42.8 nm |
| leave-one-out floor | 49.1 nm | 37.5 nm |
| checks passed | 2 of 4 | 3 of 4 (charged styryl dyes still fail `per_class`) |
| loop's best pick, from 520 nm | 131.9 nm | 76.2 nm |
| parent, from 520 nm | 20.2 nm | 11.3 nm |

The better method calibrated better, and by either one the loop found nothing better than the parent. The lab disagrees:
its four picks are all BODIPY-type, a family with one reference dye, and the shifted bands put them 60 to 77 nm too
blue. Measured, the best pick is 9 nm from 520 nm and the parent 14 nm. One shift cannot serve families with different
errors, so read the per-class residuals before trusting a comparison between families.

The band is the first root with f >= 0.1, so a dye whose lowest root sits near that threshold can be read from
different roots by two methods. At least two of the 27 reference dyes were. When a dye moves the opposite way to the others,
look at its roots before believing it.
