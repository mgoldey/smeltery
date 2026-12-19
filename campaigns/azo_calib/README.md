# Azo-dye calibration of the excited-state tier: handoff to a local machine

## What this is

`calib_run.py` computes TDA-B3LYP/def2-SVP excited states with an IEF-PCM solvent
(the Smeltery `ExcitedStates` tier, preset `tda-b3lyp-svp`, 12 roots, 1 conformer)
for azo dyes whose experimental absorption maxima come from the Joung et al.
database, on two geometries each: the tier's own MMFF conformer (`mmff`) and a
PBE/def2-SVP vacuum optimization of it (`pbe-opt`). `calib_stats.py` turns the
records into bias / MAE / RMSE / rank correlation against experiment.

It was running in a cloud container that is reclaimed whenever the session is
idle, so it kept dying. It is resumable, so a machine that stays on can finish it.

## State

- `data/calib2.jsonl`: all 29 (dye, solvent) pairs with at most 28 heavy atoms are
  complete on both geometries (13 distinct dyes). The 15 pairs left at handoff were
  finished on a 12-core local machine on 2026-12-16 (about 4.3 min per spectrum).
  The file also keeps the failed attempts (records with an `error` field: memory
  budget too small); `calib_stats.py` ignores them.
- `data/geoms/*.xyz`: the PBE-optimized geometries already computed (named by the
  first 12 hex digits of the SHA-1 of the SMILES). Keep them; they take 20-40 min each.
- `data/azo_pairs.json`: the 77 (dye, solvent) pairs of the azo subset of the
  "Joung" optical-properties-of-chromophores database (figshare article 12045567,
  titled "DB for chromophore", DOI 10.6084/m9.figshare.12045567.v3, 20,247
  chromophore-solvent combinations, its description says it was submitted to
  Scientific Data). The file was downloaded and its MD5 checked against figshare.
  Each pair has the SMILES, solvent, experimental lambda_max in nm, the number
  of reports, their spread, and the source DOIs. The figshare record's licence
  field is empty, so check the terms with the dataset's owners before
  redistributing this file.

## Setup

Python 3.11 or 3.12 (Smeltery requires `>=3.11,<3.13`), 4+ cores, about 8 GB free RAM.

    git clone https://github.com/mgoldey/smeltery && cd smeltery
    uv sync                      # installs ferric 0.1.0rc14 and RDKit from the lock
    # or: pip install -e . "ferric>=0.1.0rc14"

The records here were made with ferric 0.1.0rc14, Python 3.12.3 and RDKit
2026.9.3 on 4 cores. Use the same ferric release; a different one may shift
energies slightly.

The lock resolves RDKit 2026.9.3, the release these records were made with. An older one
moves the MMFF conformer enough that `--check` fails (2026.3.6: 0.023 eV). With 2026.9.3 the
check reproduces the stored record exactly, and on a cached PBE geometry ferric reproduces it
to 2e-10 eV, so the MMFF conformer is the only source of drift.

The 28-heavy-atom spectra need about 8.3 GB for TDA with PCM. If ferric's default
budget (taken from free memory) is lower, set `FERRIC_MEM_BUDGET_GB` (11 worked).

## Run

From this directory, with the Smeltery environment active:

    python calib_run.py --check                  # ~4 min: recomputes one stored record
    python calib_run.py --max-heavy 28 --dry-run # lists the 16 pairs left
    nohup python calib_run.py --max-heavy 28 > run.log 2>&1 &

`--check` must print `OK` (max |dE| below 0.02 eV against the stored record; on
the cloud machine it reproduced it exactly). If it prints `MISMATCH`, stop and
compare versions and thread counts before trusting new records.

Appends go to `data/calib2.jsonl`; a pair/geometry already there is skipped, so
stopping and restarting is safe. A failure is recorded as a record with an
`error` field and is retried on the next run. Cost per new dye: about 20-40 min
of PBE optimization, then 5-10 min per spectrum (two geometries x number of
solvents for that dye). Expect roughly 6-10 hours for what is left on 4 cores.

In the Smeltery repo this folder is `campaigns/azo_calib/`; run everything from it.
Set `FERRIC_MEM_BUDGET_GB` if the run reports a memory-budget error.

## Results

    python calib_stats.py 24    # pairs with <= 24 heavy atoms
    python calib_stats.py 28    # everything finished

Bring back `data/calib2.jsonl` (and `data/geoms/` if convenient).

Band definitions it reports: `S1`, the first root with oscillator strength
>= 0.1, the brightest root, and the brightest root below 700 nm. The first
bright root is the one I would use.

## Results (all 29 pairs, 13 dyes, 22-28 heavy atoms)

Per (dye, solvent) pair, `python calib_stats.py 28`:

| geometry | band | bias nm | MAE | RMSE | worst | rho |
|---|---|---|---|---|---|---|
| mmff | first f>=0.1 | -99 | 114 | 130 | 225 | +0.22 |
| pbe-opt | S1 | +28 | 34 | 43 | 88 | +0.39 |
| pbe-opt | first f>=0.1 | +5 | 32 | 39 | 88 | +0.67 |
| pbe-opt | brightest | -31 | 53 | 57 | 97 | +0.54 |

Several dyes appear in up to seven solvents, and the solvent spread of the
computed values is small (under 10 nm per dye), so the pairs are not independent.
Averaged over solvents, one point per dye:

| geometry | band | dyes | bias nm | MAE | rho | permutation p |
|---|---|---|---|---|---|---|
| pbe-opt | first f>=0.1 | 13 | +7 | 31 | +0.60 | 0.018 |
| mmff | first f>=0.1 | 13 | -94 | 111 | -0.02 | 0.53 |

So with a PBE-optimized geometry and the first bright root, the tier is roughly
unbiased with about 30 nm mean error, and ranks these dyes better than chance.
On the MMFF conformer it is not usable (about 100 nm too blue, no ranking).
The earlier interim cap-24 numbers (pbe-opt MAE 40, rho +0.31 over 10 pairs)
looked worse for two reasons, not because the small dyes are harder: averaged per
dye those 6 dyes have MAE 25.6 nm. One poorly predicted dye, the acetyl
anilino-azobenzene (+56 to +77 nm), filled 5 of the 10 pairs, and 6 dyes are too
few to rank (per-dye rho +0.26).

On a per-dye basis the optimized geometry is closer than MMFF for 9 of the 13
dyes. MMFF puts the benzothiazolyl and quinolone dyes 100-225 nm too blue; for the
two hydroxy-azo dyes, the acetyl anilino-azobenzene and nitro-phthalazinedione A
the MMFF number is the closer one.

The two sulfonated quinolone azo dyes, flagged below as possible tautomer cases,
came out at +7 nm and -38 nm (solvent-averaged), so they are not outliers here.
The worst pairs are a 24-heavy-atom acetyl/anilino azo dye (+56 to +77 nm in
every solvent) and one 28-heavy-atom naphthyl dye in DMSO (+88 nm).

## Caveats to keep in mind when reading new results

- Many of the remaining dyes are sulfonated hydroxy-azo dyes (for example the
  1-methyl-2-quinolone azo dyes). Such compounds often exist as the hydrazone
  tautomer, and in water as the sulfonate anion. The SMILES here are the neutral
  azo forms, so large errors on those dyes may be a tautomer or protonation
  mismatch, not a failure of the method. Look at them separately.
- Solvent enters only through the PCM response, with a vacuum geometry and no
  vibronic band shape; the computed value is a vertical excitation compared with
  an experimental band maximum.
- 13 dyes is a small sample, all azo, 22-28 heavy atoms; the error and the
  ranking may not carry over to other chromophore classes or sizes.
