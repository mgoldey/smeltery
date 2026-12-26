# Recommended configs: dye/quencher analogue campaigns and the deep-learning proposer

Starting points for the BHQ-type campaign, with what was measured to support each and what was not. Nothing here has
been compared against the collaborator's spectra yet: the first campaign step is the one that makes the rest
defensible (see "Order of work"). The method has been compared with published spectra of other dyes, and that
comparison sets the starting config below.

## Start from this config

```toml
[excited_states]
target_nm = 520.0                   # the emission to quench
preset = "tda-b3lyp-svp"
solvent = "dichloromethane"         # the solvent your spectra were measured in
n_roots = 12
n_conformers = 1
geometry_optimization = "pbe-svp"   # do not leave this out
band = "first"
f_bright = 0.1
```

**The geometry step decides whether the numbers mean anything.** On 13 azo dyes with published spectra, averaged over
the solvents each was measured in ([the calibration](../campaigns/azo_calib/README.md)):

| geometry | mean absolute error | rank correlation with the lab |
|---|---|---|
| PBE/def2-SVP optimized (`geometry_optimization = "pbe-svp"`) | 31 nm | +0.60 |
| the default MMFF94 conformer | 111 nm | -0.02 |

The default is the MMFF94 conformer, so the line has to be in the config. It is also most of the cost: a median of 20
minutes over the seven dyes with a recorded time, against 4 minutes for a spectrum.

`smeltery new my-dyes --from azo-dyes` writes this config with a `[calibration]` step to edit; put the collaborator's
measured dyes in its `reference.csv`. [pipelines.md](pipelines.md) has how to run it, what it costs and how to keep
finished dyes if it is interrupted.

## Order of work

1. **Calibrate the tier on measured dyes before searching.** Run 2–3 method tiers over the ~10–20 dyes the
   collaborator has already measured, fill `measured` (`excited_record.with_measurement`, with the solvent), and read
   `excited_record.validate`. Choose the tier on **Spearman first** (the loop needs the right *order*), then on the
   systematic offset, which is what a learned correction removes. Floors are unmeasured until this is done.
   In a pipeline this is the `[calibration]` step: a CSV of measured dyes, a delta shift, a leave-one-out floor and
   four pass/fail methodology checks, recomputed for whatever method the pipeline names ([pipelines.md](pipelines.md)).
2. Run the analogue scan on the chosen tier.
3. Only then consider a learned surrogate (below).

## Method tier

These timings and bands are on **unoptimized MMFF94 geometries**, the setting the table above rules out for labels: read
them for relative cost, not accuracy.

Measured here, one vacuum conformer, 4 threads, `n_roots=6`. Trans-azobenzene (24 atoms) has a literature π→π* near
320 nm, which is my recollection and not a number checked in this repo:

| preset | molecule | wall time | λmax | f | S1 (eV) |
|---|---|---|---|---|---|
| `cis-sto3g` | azobenzene | 2.3 s | none in window | – | 3.32 (f 0.007) |
| `tda-b3lyp-svp` | azobenzene | 24 s | 288 nm | 0.13 | 3.06 (f 0.040) |
| `tda-camb3lyp-svp` | azobenzene | 38 s | 252 nm | 0.33 | 3.17 (f 0.021) |
| `cis-sto3g` | push-pull azo (`CN(C)c1ccc(N=Nc2ccc([N+](=O)[O-])cc2)cc1`, 32 atoms) | 6.8 s | 374 nm | 0.01 | 3.32 (f 0.012) |
| `tda-b3lyp-svp` | push-pull azo | 78 s | 483 nm | 0.16 | 2.57 (f 0.164) |
| `tda-camb3lyp-svp` | push-pull azo | 133 s | 316 nm | 0.25 | 3.10 (f 0.089) |

For the push-pull dye I recall a visible absorption in the mid-400s nm in common solvents (from memory, not checked
here), so TDA-B3LYP's 483 nm is plausible for a vacuum calculation and CAM-B3LYP's 316 nm is far too blue (it also
moves S1 from 2.57 eV, the bright charge-transfer state, to 3.10 eV).

- **`cis-sto3g` is a plumbing tier only.** CIS pushes the π→π* band out of the 250–1000 nm window, so λmax is NaN.
  Use it for tests and dry runs, never for labels.
- **Start with `tda-b3lyp-svp`, and include `tda-camb3lyp-svp` in the calibration, not instead of it.** The
  range-separated functional is the usual advice for charge-transfer bands, but it was further from the literature
  value than B3LYP on both dyes (252 vs 288 nm on azobenzene; 316 vs 483 nm on the push-pull dye). Two molecules in
  vacuum are not evidence about the series; the calibration step is. On the 27 reference dyes of `azo-dyes`, with
  optimized geometries and solvent, the order was the other way: a leave-one-out error of 37.5 nm for CAM-B3LYP after
  its +42.8 nm shift, against 49.1 nm for B3LYP ([pipelines.md](pipelines.md)). So calibrate both on your dyes.
- The timing table has no solvent and one conformer. Both can be set (`solvent`, `n_conformers`), and each moves an azo
  band by tens of nm.
- **`drpa` and `bse` run now, but neither is a calibrated choice for dyes.** Their presets (`drpa-svp`,
  `bse-svp`) start from Hartree-Fock in vacuum; `bse` is closed shell, and ferric has not compared it with a published
  BSE code. They need ferric 0.1.0rc14 or later (a functional or solvent on `bse` needs 0.1.0rc15); the tier refuses
  with `ExcitedMethodUnavailable` otherwise. Treat them as arms to calibrate against `tda-b3lyp-svp`, not replacements.
- A dark S1 below a bright band is the normal case (azobenzene's n→π*), which is why the tier records `S1_eV`/`f_S1`
  separately from `lambda_max_nm`. A quencher is judged on the bright band; do not pick S1 as the absorption.

## Analogue scan

**Write the parent with explicit E stereo** (`/N=N/`). Unspecified azo stereo used to embed a cis geometry for 2 of
12 seeds; the tier now defaults an unspecified N=N to E, but the parent should state it anyway. E/Z isomers are not
proposed as analogues (`GPProposer(include_stereo=False)`, the default): the Z form is a photoswitching question.

**Site selection must be one mapped atom with context in a recursive SMARTS.** `substituent_scan` builds
`{site_smarts}>>[c:1]{fragment}`, so any extra atom in a multi-atom pattern is unmapped in the product and is
*deleted*: `[cH:1]:c-N=N` returned an empty pool. Use `[cH;$(c:c-N=N):1]` instead. Pool sizes measured on the
push-pull parent `CN(C)c1ccc(/N=N/c2ccc([N+](=O)[O-])cc2)cc1` with 8 substituents:

| `site_smarts` | analogues |
|---|---|
| `[cH:1]` (every aromatic CH) | 32 |
| `[cH;$(c:c-N=N):1]` (ortho to the azo) | 16 |
| `[cH;$(c:c-[NX3](C)C):1]` (ortho to the donor) | 8 |
| `[cH;$(c:c-[N+](=O)[O-]):1]` (ortho to the acceptor) | 8 |

(The parent has 4 symmetry-distinct CH sites, so 4 sites × 8 substituents = 32.)

Recommendations:

- **Substituent palette that spans the push–pull axis:** donors `OMe`, `Me`, `NH2`, `OH`; acceptors `CN`, `CF3`, `F`,
  `Cl`. This is a Hammett-style spread chosen for chemistry, not tuned; add `NMe2`/`NO2` if the parent lacks them.
- **Start with the full CH scan on the chromophore model, then narrow, and mind the cost.** On the push-pull
  parent TDA-B3LYP takes 78 s per conformer on 4 threads, but the geometry optimization in front of it is the real
  cost: at the calibration's median of about 24 minutes per dye, 32 analogues are roughly 13 hours (an estimate, not a
  timed scan). So use `n_conformers=1`, keep every dye with `--stage-cache`, and narrow to the donor/acceptor-adjacent
  sites (8–16 analogues) once the first labels show where λmax actually moves.
- **Model the chromophore, not the whole quencher.** A BHQ-type molecule carries a linker for oligo attachment: cap it
  (hydroxyethyl → methyl/ethyl) for the calculation, and exclude the attachment atom from `site_smarts` so no
  analogue changes the part the lab cannot change. Cost grows steeply with atom count.
- `n_conformers=1`, `n_roots=12`, `band="first"`, `f_bright=0.1` and `geometry_optimization="pbe-svp"`: the settings
  the calibration used. `band="first"` is what keeps a bright UV root from being read as the visible band. A pipeline
  keeps the tier's 250–1000 nm window: `window_nm` is not one of its keys, and `smeltery run` refuses it.
- **Loop settings:** `--quantity lambda_max_nm`, direction chosen by the campaign (`arm_direction`): `max` to red-shift
  toward an emitter, but a quencher is usually *matched* to an emitter's wavelength, which is neither min nor max. If
  the goal is "close to 520 nm", score `abs(λmax − target)` as the quantity rather than the raw band.

## Deep-learning proposer

**Recommendation: do not replace the GP yet.** With tens of labels, a from-scratch network is not expected to beat a GP with
a sensible kernel, and the loop's acquisition depends on well-calibrated uncertainty, which a GP gives for free.
Use the GP as the baseline every neural surrogate must beat on the same data. The neural surrogate is built so the comparison can be run; on a toy additive label it overtook the GP at a few dozen
labels, but trust measured replays over that. Prefer it when there are ≥ a few hundred labels, or when it can be pretrained.

What would make a neural surrogate worth building, in order of expected payoff:

1. **Multi-fidelity / Δ-learning, not a bigger model.** Labels come at three levels: a cheap tier, TDDFT, and the lab.
   Predict the *correction* (lab − TDDFT, TDDFT − cheap) from a baseline that already carries most of the signal. This
   is where a GP-or-network most reduces label need, and the records already store `method_tier` to do it safely.
2. **Pretraining on public absorption data**, with solvent as an input. Public experimental absorption datasets of
   organic chromophores exist and 2D message-passing networks trained on them are the established baseline for
   this property; check the dataset's licence before use, and I have not verified a specific one here.
3. **A 2D directed-MPNN (Chemprop-style) before an equivariant 3D model.** λmax of a conjugated dye is dominated by
   topology and substituent electronics; the 3D conformer matters mostly through twist angles. Try the 2D model
   first; add an equivariant 3D model only if residuals correlate with conformation.

Starting configs (untuned; a baseline to be compared, not a recommendation backed by results):

| | 2D D-MPNN (first) | Equivariant 3D (later) |
|---|---|---|
| input | SMILES + solvent descriptors | conformer ensemble, radial cutoff ≈ 5 Å |
| size | hidden 300, depth 3, dropout 0.1 | 3 interaction layers, ~64 channels, ℓmax 1–2 |
| target | standardised `lambda_max_nm` | same, invariant readout |
| loss | Gaussian NLL weighted by label SEM | same |
| uncertainty | deep ensemble of 5 | deep ensemble of 5 |
| training | lr 1e-3 with warmup, batch 16–32, early stop on CV | same |

- **Uncertainty is the requirement, not the architecture.** Expected improvement needs a calibrated `sd`. A
  5-member ensemble with heteroscedastic loss is the simplest honest choice; a single network's output is not usable
  as `sd`.
- **Use the SEM the records already carry** as the per-point noise in the loss, as the GP does. Single-conformer
  labels have none; they fall to a floor.

### Gaps in what is built

The first two gaps listed here earlier are closed ([surrogate-evaluation.md](surrogate-evaluation.md)): the
`Surrogate` protocol now passes SMILES, and `evaluate` reports calibration (negative log-likelihood, interval coverage,
`z_rms`) alongside error, with a simulated active-learning replay as the comparison the loop is judged on.

- **A neural surrogate exists** (`propose.neural`, an optional `neural` extra: a 2D D-MPNN ensemble with the heteroscedastic
  loss recommended above, tracked with `propose.tracking.track_fit` including checkpoints). It has only been trained on
  a synthetic additive label ([surrogate-evaluation.md](surrogate-evaluation.md)); pretraining and multi-fidelity (Δ)
  learning are built (`propose.neural.pretrain`, `propose.multifidelity`) but only exercised on synthetic data.
  Solvent features exist (`propose.solvent`) from an unverified table; the QM tier computes in vacuum unless `solvent`
  is set. A vetted public pretraining set and a 3D equivariant model are not built.
- **The replay needs retrospective labels.** The collaborator's measured dyes are the natural set; until there are enough
  of them the only replay is the synthetic example, which says nothing about measured spectra.

## What is not claimed

No preset has been compared against the collaborator's spectra. The starting config has been compared with published
ones: 31 nm mean absolute error on 13 azo dyes, in-sample, and 49 nm leave-one-out over 27 dyes of six classes. Dyes
closer together than that are not resolved. The bands in the timing table have no measured error. That table is two
molecules on one machine, and the run times for a whole pipeline or scan are estimates. The network
configurations are conventional starting points that nobody has trained on this problem.
