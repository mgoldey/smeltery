# Active learning: an external model drives the funnel

`smeltery al run` is a loop. An external model proposes candidate molecules, smeltery scores them through the paired-
ΔΔE funnel, the scores and their uncertainty go back to the model, and it proposes the next batch. smeltery does the
chemistry and the recording; the model does the choosing. Each iteration is an ordinary campaign job
([jobs.md](jobs.md)), so the ceiling, the stage store (reuse by digest) and `cancel` all apply — there is no second
execution path.

```sh
pip install 'smeltery[mcp,attestation,rdkit]'
smeltery al run --loop halogen-scan --target pocket.pdb \
  --reference-smiles "c1ccccc1C(=O)O" \
  --proposer mymodel:proposer \
  --iterations 5 --batch 8 --budget 40 --out runs/halogen-scan
```

## The proposer

The external model is any object with a `propose` method:

```python
class Proposer(Protocol):
    def propose(self, history: list[ScoredCandidate], n: int) -> list[str]: ...  # at most n SMILES
    # optional:
    def fit(self, history: list[ScoredCandidate]) -> None: ...

    seeds: Mapping[str, int]  # recorded when the proposer exposes its own integer seeds
```

`ScoredCandidate` carries the canonical `smiles`, its `name`, the `score` (the paired ΔΔE mean against the reference,
**lower is better**), its `uncertainty` (SEM), `n_poses` and the `iteration` it was scored in. The proposer sees the
whole scored history and returns raw SMILES; the loop canonicalizes them (RDKit), drops the unparseable (a warning,
not a stop) and **dedups against everything already scored, the reference, and within the batch**, so re-suggesting a
molecule costs nothing. The funnel ranks analogues against each other, so a batch needs at least two new candidates;
once the proposer can offer fewer, the loop stops (`exhausted`).

`--proposer module:obj` imports `module` and takes `obj` (a class or zero-arg factory is called). Its identity is
recorded from what is observable, never guessed: the dotted ref, module, class, `module.__version__` when present,
and the sha256 of the module's source file.

### The built-in proposer

For a demo or a test, `--pool FILE` uses the dependency-free `PoolProposer`: it draws unscored SMILES from a fixed
pool (one SMILES per line in `FILE`), deterministically shuffled by `--seed`. No ML.

```sh
smeltery al run --loop demo --target pocket.pdb --reference-smiles "CCO" \
  --pool alcohols.smi --seed 0 --iterations 3 --batch 2 --out runs/demo
```

### The uncertainty-aware proposer

`--acquisition` swaps the random draw for `smeltery.al_proposers.UncertaintyProposer`, which fits a Gaussian process
(Tanimoto kernel on Morgan count fingerprints, each score weighted by its SEM) to the scored history and picks the
unscored pool members with the best acquisition value. It needs only numpy; without RDKit it falls back to hashed
SMILES 3-grams.

```sh
smeltery al run --loop demo --target pocket.pdb --reference-smiles "CCO" \
  --pool candidates.smi --acquisition lcb --seed 0 --iterations 5 --batch 8 --out runs/demo
```

- `--acquisition lcb` (lower confidence bound, `mean - kappa*sd`, `--kappa` default 1), `ei` (expected improvement) or
  `random` (the same proposer without a model, as a control). Scores are minimised.
- The first iteration, with no scored history, is the same seeded draw `PoolProposer` makes. A batch is chosen
  greedily with fantasised outcomes so it spreads out. Scored molecules, the reference and duplicates are never
  re-proposed.
- Deterministic given `--seed` and the history. The seed is recorded as `proposer_seeds = {"uncertainty": seed}`, and
  the acquisition, kappa, xi and featurizer in the proposer identity's `params`.
- From Python: `UncertaintyProposer(pool, seed=0, acquisition="ei", generator=fn)` also takes a
  `generator(rng, k) -> SMILES` that adds fresh candidates each iteration. `--proposer module:Class` instantiates a
  class; `smeltery.al_proposers:UncertaintyProposer` with no pool proposes nothing, so use `--acquisition` or your own
  module.

Measured on a synthetic landscape (`tests/test_al_proposers.py`: 312 molecules, additive substituent effects, a
fake scorer, 20 seeds, batch 4), the mean best score so far after iterations 1 to 6 was:

| proposer | 1 | 2 | 3 | 4 | 5 | 6 |
|---|---|---|---|---|---|---|
| `PoolProposer` (random) | -0.847 | -1.321 | -1.486 | -1.639 | -1.639 | -1.749 |
| `lcb` | -0.847 | -1.522 | -1.894 | -2.153 | -2.291 | -2.299 |
| `ei` | -0.847 | -1.526 | -1.994 | -2.249 | -2.276 | -2.295 |

The optimum is -2.299. This landscape is learnable by construction; it shows the machinery works, not how much it
helps on the funnel's real surface, which has not been measured.
### The Gaussian-process proposer

`smeltery.propose.GPProposer` is a worked proposer behind the same boundary (`--proposer smeltery.propose:GPProposer`,
or injected into `run_loop`). It enumerates a candidate pool off the series parent (`generate.enumerate`), filters it
to a **congeneric pool** (shares the parent's scaffold — the only set on which relative descriptors and paired scores
compare), fits a **Gaussian process on Morgan fingerprints + the relative descriptors of `generate.substitution`**
with **per-point noise from each label's SEM**, and selects each batch by **expected improvement with
fingerprint-distance diversity**. The surrogate is swappable (`propose.base.Surrogate`): an equivariant GNN that
implements `fit`/`predict` drops into `GPProposer(surrogate=...)` and is scored head-to-head against the GP with
`propose.compare_surrogates`. `GPProposer.predict_record` exposes the posterior for an excited-state record's
`prediction` slot (the model's call *before* the calculation).

### The quantity the loop scores on

`--quantity` (default `paired_ddE`) is the `results` key the proposer's history is seeded from (`al._scores_for`) and
the quantity an arm is compared on (`core_record.arm_metrics`, which take it and a direction). A dye or quencher
campaign ranks on its own funnel quantity — e.g. `--quantity lambda_max_nm` for an absorption maximum — rather than
the paired ΔΔE the small-molecule funnel writes. The excited-state result record (`smeltery.excited_record`) produces
exactly the `results` shape these read.

The proposer's history is lower-is-better, so the loop minimises an **objective** on the quantity (`al.Objective`):
its known direction by default (`paired_ddE`: min), `--direction max` to push it up (a red-shifted absorption
maximum), or `--target-value X` to approach a value (a quencher band matched to a fluorophore's emission, in the
quantity's unit). A quantity with no known direction is minimised, as the loop always has, unless `--direction` or
`--target-value` is given. For a wavelength such as `lambda_max_nm` that drives the absorption to the blue, so a
wavelength loop normally passes `--target-value`. Under `max` the score is the negated mean, under a target the distance to it; the manifest then records the
`objective` and each candidate's raw `value` beside its `score`, and refuses to resume under another objective. A
`paired_ddE` loop's manifest has neither key.

```
smeltery al run --loop bhq --target pocket.pdb --reference-smiles "..." --pool pool.smi \
  --iterations 4 --batch 6 --out loops/bhq --quantity lambda_max_nm --target-value 580
```

### Scoring with the excited-state screen

A loop iteration normally screens through the pocket funnel, which has no excited-state stage. For a dye or quencher
objective, `--excited PRESET` swaps the funnel for the excited-state screen (`smeltery.excited_screen.ExcitedScreen`):
each batch is labelled by the `ExcitedStates` tier ([tiers/excited_states.md](tiers/excited_states.md)) and the
objective reads the result.

```
smeltery al run --loop bhq --excited tda-b3lyp-svp --solvent water \
  --reference-smiles "CN(C)c1ccc(/N=N/c2ccc([N+](=O)[O-])cc2)cc1" --pool pool.smi \
  --iterations 4 --batch 6 --quantity lambda_max_nm --target-value 580 --out loops/bhq
```

`--solvent` (a name or a dielectric constant; a number also needs `--solvent-optical-epsilon`) and
`--solvent-response nonequilibrium|equilibrium` turn on the implicit-solvent response; `--n-conformers` and `--n-roots`
override the tier, and `--conformer-weighting mmff-boltzmann` (with `--temperature-K`) weights each molecule's conformers by their MMFF94 energies instead of equally ([tiers/excited_states.md](tiers/excited_states.md) says what that is and is not). `--geometry-optimization pbe-svp` relaxes each conformer at PBE/def2-SVP in vacuum before its spectrum: minutes per molecule instead of seconds, and on the full azo calibration (13 dyes, 29 dye-solvent pairs) it cut the first bright root's per-dye mean absolute error from 111 nm (MMFF94 geometries) to 31 nm. The optimization is part of the tier identity and the cache key. `--band first --f-bright 0.1` reads `lambda_max_nm` as the lowest-energy root with f >= 0.1 instead of the brightest one, which was the better reading of the measured azo band. With all of these and 12 roots the tier carries a measured floor, the only excited-state configuration that does:

```sh
smeltery al run --loop azo --excited tda-b3lyp-svp --solvent ethanol --n-roots 12 --n-conformers 1 \
  --geometry-optimization pbe-svp --band first --f-bright 0.1 \
  --reference-smiles "CCN(CC)c1ccc(/N=N/c2ccc([N+](=O)[O-])cc2)cc1" --pool dyes.smi --acquisition ei \
  --quantity lambda_max_nm --direction max --iterations 4 --batch 4 --out runs/azo
```

([tiers/excited_states.md](tiers/excited_states.md), Systematic floor; `examples/azo_dye_demo.py` replays the calibration.) It writes, per iteration, `run-<digest>.json` (`results` for `lambda_max_nm`, `E_max_eV`, `f_max`,
`S1_eV`, `f_S1`, the shape `--quantity` reads) and `excited.jsonl` (the full per-molecule `smeltery.excited/1`
records). What it is, and is not:

- **No target, no poses.** `--target` is not taken (the manifest records `target: ligand-only`); the tier builds its own
  conformers, as it does outside the loop.
- **In process, not a campaign job.** The job backend's ceiling and `cancel` do not apply. Reuse is the stage store
  (`smeltery.reuse`): `<out>/stages` by default, or the one `--stage-cache DIR` / `SMELTERY_STAGE_CACHE` names. Each
  molecule is stored under the key `smeltery run` gives it in an `[excited_states]` pipeline (canonical SMILES, the
  reference, the tier's level of theory and settings, the code identity), so the reference is computed once per loop,
  a restart does not recompute finished molecules, and a molecule a pipeline run already computed with the same
  reference and tier is read back. The code identity is the smeltery source files the molecule's computation ran
  (traced), not the whole package, so editing unrelated code keeps stored molecules. A molecule's optimized geometry
  is stored on its own and shared by every excited-state method run on it (a calibration across methods, or a
  rescore of the loop's best at a better level, optimizes each geometry once). As everywhere, an unverified or dirty
  ferric build turns reuse off.
- **Priced from measurement, not prediction.** A TDDFT or BSE cost depends on the molecule, so there is no structural
  cost model. The screen records each molecule's process CPU time when it computes it (`screen.cpu_s` in the stage store).
  `--budget` prices an iteration as the molecules not yet labelled times a per-molecule price: `--cpu-h-per-molecule`
  when you state one, otherwise the mean of the CPU time measured so far in this loop (read back from the stage store on a
  resume, for this level of theory only). With neither, `--budget` refuses: the first iteration of a fresh loop cannot
  be priced, so state a price (time one molecule first; see the cost table in
  [excited-state-campaign.md](excited-state-campaign.md)). The budget is on the predicted CPU-hours, as for the funnel.
- **Its own attestation core record.** `attestation/run.json` beside the run record (`smeltery.excited_core`; needs the
  `attestation` extra, otherwise it says so and writes none), and the manifest's `core_record_sha256` is its digest, so
  `attest runs` reads the iteration. It states the loop as the family and the iteration as the arm, the tier and every
  setting as `config`, the conformer seed, ferric, Python, RDKit and NumPy as dependencies, and per molecule and
  quantity `<quantity>.mean|sem|n` (`labels.molecule`; a null, such as the `sem` of one conformer or the `lambda_max_nm`
  of a molecule with no bright band, is left out rather than written). For a min or max objective the arm also gets
  `best_<quantity>` and `mean_<quantity>`, the label-free scalars `attest runs compare` ranks arms on; a target-value
  objective gets none, because "best" there is a distance, not a min or a max of the label. It passes attestation's
  conformance suite (`tests/test_excited_core.py`).
- **A molecule the tier fails on** (no conformer embeds, SCF or response does not converge) is recorded with the
  reason, `n = 0` and null labels, and the loop goes on; it is not retried or cached. A batch where every molecule
  fails ends the iteration `failed`.
- The floors stay unmeasured until the tier is calibrated on measured dyes, so a loop on these labels ranks by the
  computed quantity and says nothing yet about the lab value.

## Cost and the budget

Each screen is priced by the same cost model the MCP tools use ([mcp.md](mcp.md)); `--budget CPU_H` is a ceiling on
the loop's **total predicted CPU-hours**. Before submitting an iteration the loop prices it, and if spending it would
cross the budget it stops (`over_budget`) rather than part-running. A screen that cannot be priced counts as over the
budget, never under it. The per-screen `SMELTERY_MAX_CPU_HOURS` / `SMELTERY_MAX_CANDIDATES` ceilings still apply;
`--confirm` overrides them, as in `screen_candidates`.

## What it records, and why `attest runs compare` works

The loop is **one attestation family, `al:<loop-name>`, with one arm per iteration, `iter-NNN`**. That is the choice
that makes `attest runs compare al:<loop-name>` meaningful: it ranks the arms of a family by a shared metric, so with
each iteration an arm the comparison becomes the proposer's learning curve — did the best score fall across
iterations? One family per iteration would give each iteration its own single-arm family with nothing to compare
across them.

**The record is correct the first time it is written, and is never rewritten afterwards.** A finished core record is
the artifact of record: its bytes are what other readers hash (the job's own `settle`, a dataset's
`source_runs[].record_sha256`, a ledger scan). So the loop hands everything over at **submit** instead — the campaign
job carries the arm and the loop's `ext` namespace (`JobSpec.arm` / `JobSpec.ext`, validated by `jobs.check_spec`,
reaching the run as `smeltery run --arm --ext-json`; see [jobs.md](jobs.md#arm-and-ext)) — and the run states them
when it writes its record. What the record then carries:

- `family = al:<loop>`, `arm = iter-NNN`;
- `ext.smeltery.al`, beside the run's own `ext.smeltery`: the loop name, the iteration index, the proposer's recorded
  identity and its exposed seeds, the batch it proposed, the budget, what was spent before, and this screen's
  *predicted* cost. All of it is known before the run starts — nothing post-hoc;
- `best_paired_ddE` and `mean_paired_ddE`: label-free, direction `min`, the quantity's unit, **derived from the run's
  own results** (the lowest / mean paired ΔΔE among its analogues). These are what `compare` ranks the arms by: the
  per-analogue `paired_ddE.*` metrics cannot serve, because each iteration screens different molecules and so carries
  different `labels.analogue`. They are emitted only for a run whose submitter named an arm — an arm exists to be
  compared — so every other smeltery record is unchanged.

The loop's own cross-iteration summary (every iteration's batch, scores, uncertainties and batch best) lives in
`al-manifest.json`, which is the loop's artifact; the records carry the per-arm scalar, and the manifest carries the
curve and the chain of record digests.

Grouping needs the `attestation` extra, as campaign jobs do. Both backends carry the arm and ext: the local one hands
them to the run (`smeltery run --arm --ext-json`), and `SMELTERY_BACKEND=temporal` carries them in the workflow's
input to its record stage, so on either one each iteration's core record states its family and arm at its first
write.

## The loop manifest and resume

`<out>/al-manifest.json` (canonical JSON) is the audit trail: the loop, the reference, the proposer's identity, the
budget, and one entry per iteration — its run directory, its `core_record_sha256` (the sha256 of the record **as the
job wrote it**; the loop reads it and never writes the file), its family/arm, its scored candidates and the batch
best. It is rewritten after each iteration. A loop
stopped by `Ctrl-C`, a crash or `smeltery cancel` **resumes** from it: re-running the same command into the same
`--out` keeps the iterations already recorded complete, re-seeds the proposer's history from their scores, and
continues.

## Exit and stop reasons

`smeltery al run` exits 0 when it ran (2 on a bad argument or a refusal). The manifest's `stopped.reason` is one of
`iterations` (ran them all), `exhausted` (fewer than two new candidates), `over_budget`, or `failed` (an iteration's
screen did not complete — its reason is in `stopped.detail`).

## Library

`smeltery.al.run_loop(...)` takes an injected `settings` and an optional `backend`, and returns the `LoopManifest`;
`smeltery.al.{Proposer, ScoredCandidate, PoolProposer, load_proposer}` are the rest of the surface. `tests/
test_active_learning.py` drives a 2–3 iteration loop on the fake engine against a `LocalJobBackend`, as the MCP and
job-backend tests do.
