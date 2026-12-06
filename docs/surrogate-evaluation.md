# Evaluating and recording a surrogate

The ML-ops layer around the active-learning proposer ([active-learning.md](active-learning.md)): how to tell whether a
surrogate is any good, how to compare two of them on the metric the loop is judged by, and how to keep a reproducible
record of the result. Everything is in `smeltery.propose` and needs only numpy and RDKit.

The data side already exists: [dataset-export.md](dataset-export.md) pins a table by content digest and `export split`
versions its splits. This is the model side: it records what was done with a labelled set. Pass the dataset's content
digest as `extra_data={"dataset_sha256": ...}` to link the two.

## The surrogate protocol takes molecules

```python
class Surrogate(Protocol):
    def fit(self, F, D, y, sem=None, smiles=None): ...  # F fingerprints, D relative descriptors
    def predict(self, F, D, smiles=None): ...  # -> (mean, sd)
```

`smiles` is the canonical SMILES of each row, in row order, so a network that builds a graph or reads conformers is
handed the molecules. It is optional: a surrogate whose methods take only the arrays still works (`base.call_fit` passes
`smiles` only to one that accepts it). `GaussianProcess` ignores it.

## Predictive metrics, with calibration

`evaluate.predictive_metrics(y, mean, sd, label_sem)` reports `mae`, `rmse` and `spearman`, and also what the loop's
acquisition depends on: `nll` (Gaussian negative log-likelihood), `coverage_68` / `coverage_95` (the fraction of labels
inside ±1 and ±1.96 predicted sd) and `z_rms` (about 1 when calibrated; above 1 is over-confident). Error alone cannot
tell an honest model from an over-confident one with the same error; `tests/test_propose_mlops.py` shows two predictors
with identical MAE and RMSE whose `nll` differs by more than one nat.

The label's own SEM is added to the predicted variance before scoring (`include_label_noise`, default on), because a
surrogate's `sd` is the uncertainty of the underlying function and the label also carries measurement noise.

`evaluate.cross_validate(history, make_surrogate, parent_smiles=..., k=5)` returns out-of-fold predictions and these
metrics (`k=None` is leave-one-out), with a fresh surrogate per fold and a seeded split.

## Simulated active learning

The loop is judged on how fast it finds a good molecule, so `evaluate.replay` runs a real proposer against a
retrospective labelled set `{smiles: (value, sem)}`, "buying" labels a batch at a time from a fixed initial batch, and
reports the best value after each iteration and the regret against the best label in the set.
`compare_replays(labels, {"name": factory(seed)}, seeds=..., n_initial=..., iterations=..., batch=...)` gives every
proposer the same initial batch for each seed, so a difference is the proposer and not the start. Build a proposer's
pool from the labelled set with `GPProposer(candidates=list(labels))`; a proposed molecule with no label is dropped,
never invented. The collaborator's measurements can serve as such a set once there are enough of them.

## Run records

`runrecord.record_cv(...)` and `runrecord.record_replay(...)` run an evaluation and write a record to a directory:

| field | content |
|---|---|
| `subject` | the surrogate or proposer: module, class, sha256 of its module source, its config |
| `data` | `data_sha256` of the labelled points (order-independent), their count, the parent |
| `parameters`, `seeds` | the evaluation's settings and every seed |
| `metrics` | the results |
| `environment` | python, numpy, rdkit, smeltery and ferric versions |
| `record_id` | sha256 of everything above |

There is no timestamp and no host name, so the same evaluation of the same data by the same code is byte-identical:
`examples/surrogate_replay_synthetic.py` run twice into two directories gives the same three files. Writing a record
that already exists is a no-op; `read_records` recomputes every id and raises on an edited file, so a hand-tuned number
cannot be read back as a measured one. `group_by_data` groups records by data digest, and `leaderboard` ranks within a
group by a dotted metric (`metrics.nll`, `metrics.final_mean_regret`); only records on the same data are comparable.

Fitted state (a fitted kernel, arrays) is not configuration and is not recorded; a candidate list longer than 20 is
recorded as its length and sha256.

## Tracking runs: attestation core records and MLflow

Training and evaluation runs are tracked the way every other smeltery run is: an `attestation.run/1` core record in
its own run directory, mirrored to MLflow. `propose.tracking` is the entry point (`track_cv`, `track_replay`, or
`track_run` around any `compute() -> (metrics, curves)`, which is what a neural surrogate's training loop will call).

```
<root>/<run_id>/attestation/{history.jsonl, digests.json, run.json}
```

| core record field | surrogate run |
|---|---|
| `family` | `<kind>:<data sha256[:12]>`: runs on the same labelled data, the only ones that compare |
| `arm` | the surrogate or proposer name |
| `config` | the surrogate's configuration and the evaluation's parameters |
| `data` | the labels' content digest (role `input`) and the manifest |
| `metrics` | final scalars with direction (`nll` min, `spearman` max, `final_mean_regret` min) |
| `history` | curves in the `history.jsonl` sidecar: mean regret and best-so-far per iteration; a training loop's loss curves go here |
| `seeds` | every seed used |
| `code`, `dependencies` | smeltery's identity on the dependency ladder; python, numpy, rdkit, mlflow |
| `ext["smeltery.surrogate"]` | subject identity (module source sha256), data size and parent, the MLflow run id |

MLflow (`pip install 'smeltery[tracking]'`, optional) is the live view: parameters, metrics (curves as stepped
metrics) and tags. It is not the record. The two reference each other without rewriting a finished record: the MLflow
run is started first and its id goes into the record's `ext`; after the record is written the run is tagged
`attestation.run_sha256` and `attestation.run_dir`. A run that raises is marked FAILED in MLflow and leaves no core
record. `read_runs` reads the directory back through the schema reader and `leaderboard` ranks within a family.

Notes: the extra installs `mlflow-skinny`, which has no SQL backend, so use a tracking server
(`MLFLOW_TRACKING_URI=http://...`); MLflow now refuses its local file store unless `MLFLOW_ALLOW_FILE_STORE=true`
(the tests set it). Unlike `runrecord`, tracked runs carry timestamps, so repeating an evaluation is a new run, not a
byte-identical one. Checkpoints are not tracked yet: there is nothing to checkpoint until a neural surrogate exists.
`runrecord` remains as the content-addressed form for results that must be byte-reproducible.

## The neural surrogate

`propose.neural.NeuralSurrogate` (`pip install 'smeltery[neural]'`, PyTorch) is a Chemprop-style directed
message-passing network, deep-ensembled, behind the same `Surrogate` protocol as the GP. It reads the molecular graph
from `smiles` (atoms, bonds, charges, and E/Z stereo, so an azo dye's trans and cis forms differ) plus the relative
descriptors; the fingerprint is unused.

- **Heteroscedastic loss with the measured noise built in.** Each member predicts a mean and a log-variance and is trained
  on the Gaussian NLL with variance `exp(logvar) + sem^2`: a point with a large SEM pulls the fit less, as in the GP,
  and the learned variance is only what the SEM does not explain.
- **Uncertainty** is `sqrt(mean(learned var) + var(member means))` over 5 members by default, in the units of `y`;
  it excludes the label SEM (like the GP's), which `evaluate` adds back.
- Targets are standardised, so it is equivariant to the units of `y` (tested). Training is deterministic for a seed,
  leaves the process RNG alone, warms the learning rate up then decays it, and early-stops on a held-out slice only when
  there are at least 40 points (below that it trains the fixed number of epochs).
- `save` / `load` write one checkpoint file; `GPProposer(surrogate=NeuralSurrogate(...))` uses it in the loop.

`tracking.track_fit` records a training run: train and validation loss per epoch go to the history sidecar and MLflow,
and the checkpoint (`model.pt`) is written into the run directory, so the manifest binds it by digest and MLflow keeps
it as an artifact.

**What was measured** (4-fold CV, label SEM 1, mean absolute error / interval coverage at 95%; 64 para-disubstituted
benzenes with a purely additive synthetic label, `hidden=64`, 150 epochs, 5 members, CPU):

| labelled points | GP MAE | NN MAE | GP NLL | NN NLL | NN CV time |
|---|---|---|---|---|---|
| 20 | 2.84 | 3.54 | 2.53 | 3.01 | 9 s |
| 40 | 1.35 | 0.93 | 1.93 | 1.88 | 16 s |
| 64 | 0.93 | 0.54 | 1.75 | 1.69 | 22 s |

This is a plumbing check on an easy additive label, one seed and one split, not evidence about spectra. It shows the
network trains and is calibrated enough to compare (at 20 points its `z_rms` is 1.29, over-confident, while the GP is
conservative at 0.59), and that the crossover where it matches the GP on this toy is a few dozen labels. Whether that
holds for measured absorption maxima is exactly what `replay` on the collaborator's dyes is for.

## Pretraining and multi-fidelity learning

Two ways to spend cheap labels so that few costly ones are needed.

**Multi-fidelity (Δ) learning**, `propose.multifidelity`. `DeltaSurrogate(base=model, parent_smiles=...)` is a
`Surrogate` that fits `base` on a lower level (`set_lower(smiles, y, sem)`: a cheap method tier) and a delta model on
`high - base`, predicting `base(x) + delta(x)` with `sd = sqrt(sd_base^2 + sd_delta^2)`. A top-level molecule that has
a lower label uses the difference of the two labels directly; one that does not uses the base prediction, and the
base's own uncertainty goes into that point's noise. `chain(levels, model, parent)` stacks cheap -> TDDFT -> lab.
`levels_from_records` groups `smeltery.excited/1` records by `method_tier.id`, with the measured values as the top
level. It drops into `GPProposer(surrogate=...)`, `cross_validate` and `replay` unchanged.
A cross-validation of it holds out top-level points only, so the cheap label stays available for every molecule: that
is the situation it is for (the cheap tier runs on every candidate), and should be stated when quoting a number.

**Pretraining**, `NeuralSurrogate.pretrain(smiles, y, sem, D)`. Trains the ensemble on a large set; the next `fit`
starts every member from those weights and fine-tunes on the target set at `finetune_lr` (optionally with the encoder
frozen, `freeze_encoder`). `propose.labelsets` reads such a set (`load_labels`: canonicalises, merges repeats, drops
and counts unparseable or non-finite rows, content digest) and `overlap` / `without` find and remove molecules that
are also in the set you will evaluate on. **smeltery ships no dataset and has not verified any**: obtain a public
absorption set yourself and check its licence. Pretraining labels must be the same property as the target (λmax of
the same kind of band); give them a solvent column (below).

`tracking.track_pretrain` records a pretraining run (the label set's digest is the run's data; the checkpoint
`pretrained.pt` is bound by the manifest). `track_fit` and `track_cv` of a pretrained surrogate record `pretrained_on`
(its set's digest) and `pretrain_overlap_with_data`: how many of the molecules being trained or judged on were in the
pretraining set. A nonzero count means the evaluation is contaminated; the record says so rather than hiding it.

**What was measured** (synthetic, as above: 78 para-disubstituted benzenes over 12 substituents with an additive
label; 6 costly labels, 12 test molecules, mean absolute error, 5 seeds; the cheap tier is the same trend with a
−35 offset and a 0.9 slope, 60 molecules, disjoint from the test set):

| model | mean MAE |
|---|---|
| GP on the 6 costly labels | 7.58 |
| Neural ensemble on the 6 costly labels | 7.54 |
| Neural ensemble pretrained on the 60 cheap labels, fine-tuned on 6 | 3.13 |
| GP Δ-model (cheap base + delta on 6) | 1.96 |

On this toy the Δ-model wins because the cheap tier is a smooth, learnable transform of the costly one, which is the
case it is built for, and pretraining roughly halves the neural error. It is a check that the machinery does what it
should, not evidence about TDDFT or measured spectra, where the cheap tier's error is not a constant offset (CIS can
miss the band entirely; see the campaign doc). Whether a tier is a useful base is decided by the calibration step.

## Solvent features

An absorption maximum moves with the solvent, so labels measured in different solvents, or a vacuum calculation
corrected towards a measurement in solution, need the solvent as an input. `propose.solvent` describes a solvent by six
numbers appended to the descriptor block `D` (`features.featurize(..., solvent="MeCN")` makes `D` nine wide instead of
three): the dielectric and refractive-index reaction-field functions `f(ε)` and `f(n)`, Reichardt's normalised
`ET(30)`, and the Kamlet–Taft `α` (H-bond donor), `β` (acceptor) and `π*` (dipolarity). `vacuum` is all zeros, the
origin, as the series parent is the origin of the relative descriptors.

**The table is not verified.** Its 17 solvents (water, alcohols, acetonitrile, DMSO, DMF, ethers, chlorinated
solvents, aromatics, alkanes, ethyl acetate, dioxane) are approximate values written from memory, good for ordering
solvents by polarity and hydrogen bonding and not for quoting. Check them against a source and correct them with
`solvent.register(Solvent(...), override=True)`. An unknown solvent name raises `UnknownSolvent`; it is never guessed,
and a label set drops such rows and counts them (`n_unknown_solvent`, `unknown_solvents`) rather than losing them
silently.

Where it goes:

- `GPProposer(solvent=...)`, `cross_validate(solvent=...)`, `track_cv` / `track_fit(solvent=...)`: the solvent the
  history's labels are for. One solvent means constant columns, which the GP and the network standardise to nothing, so
  nothing changes for a single-solvent campaign (tested: identical proposals).
- `LabelSet` rows take a solvent (`load_labels(solvent_col=...)`); the same dye in two solvents is two points, repeats
  merge only within a solvent. Mixed-solvent sets are what pretraining is for: `track_pretrain` featurises each row with
  its own solvent and records the set's solvents, and a pretrained network keeps the pretraining descriptor scaling when
  it is fine-tuned in one.
- `DeltaSurrogate.set_lower(..., solvent="vacuum")`: the base is always asked in the lower level's solvent
  (`base_solvent` when that level has several), and the delta sees the target solvent, so what it learns is "measured in
  acetonitrile − computed in vacuum", the correction a calculation needs to match the lab.

Toy check (synthetic, as above): 7 substituents' worth of para-disubstituted benzenes in 6 solvents with an additive
label plus a solvent shift of `40·ET_N + 10·π*`, 126 training and 42 held-out points; a GP given the solvent features
has a mean absolute error of 0.48 on the held-out points against 14.1 without them (label standard deviation 20.9). That
shows the features carry the information and the plumbing delivers it; it does not show that these six numbers
capture a real dye's solvatochromism, which depends on the dye's own ground- and excited-state dipoles (a specific
interaction a table of solvent constants cannot see). Whether they do is a question for the collaborator's data in
more than one solvent.

## What the synthetic example shows, and what it does not

`examples/surrogate_replay_synthetic.py` builds 1,005 singly and doubly substituted azobenzenes with made-up
absorption maxima (additive substituent effects plus a donor-acceptor synergy, noise 3 nm), buys 6 + 6 × 4 = 30 labels,
and averages 10 paired seeds:

| | regret by iteration (nm, mean over seeds) | reached the best |
|---|---|---|
| GP proposer | 40.5, 37.3, 32.2, 22.2, 18.5, 14.9, 10.9 | 2 / 10 |
| random | 40.5, 37.6, 33.8, 31.1, 25.5, 25.5, 24.9 | 0 / 10 |

and 5-fold cross-validation of the GP on 50 labels gives MAE 10.3 nm, Spearman 0.91, `z_rms` 0.64 and 100% of labels
inside the 95% interval: it ranks well, and its `sd` is **conservative** (too wide), which makes it explore more than
it needs to.

This is a synthetic, additive signal that a fingerprint model can capture by construction. It shows that the harness
works and that the GP learns a real signal. It does not show how the GP will do on measured spectra, and ten seeds is
a small sample.

## Gaps this closed

- The surrogate protocol now carries SMILES.
- Calibration is reported, not only error.
- A simulated-replay comparison exists, so a neural surrogate can be judged on the loop's own metric.

The GP was also fixed here: it used a fixed kernel amplitude and no target scaling, so on labels in nm it collapsed
toward the mean. Targets are now standardised inside `fit` and `sigma_f` and the length scale are chosen by marginal
likelihood; `test_the_gp_is_equivariant_to_the_units_of_the_targets` guards it.

## Not built

No verified solvent table and no explicit solvent in the Smeltery tier's own calculation (it is vacuum), no bundled pretraining dataset, no 3D equivariant model, no CLI around these functions,
and no automated retraining. Those belong with the first neural surrogate, once its needs are known.
