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

## State at handoff

- `data/calib2.jsonl`: 29 finished records, 14 of the 29 (dye, solvent) pairs with
  at most 28 heavy atoms complete (both geometries). 15 pairs remain, all 27 or
  28 heavy atoms.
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

## Results so far (cap 24: 10 pairs, only 6 distinct dyes, 22-24 heavy atoms)

| geometry | band | bias nm | MAE | RMSE | worst | rho |
|---|---|---|---|---|---|---|
| mmff | first f>=0.1 | -17 | 61 | 76 | 147 | -0.15 |
| pbe-opt | first f>=0.1 | +35 | 40 | 47 | 77 | +0.31 |

Optimized geometries roughly halve the error; ranking is still poor. Four of
the ten pairs are one dye in four solvents, so there are about six independent
points.

## Caveats to keep in mind when reading new results

- Many of the remaining dyes are sulfonated hydroxy-azo dyes (for example the
  1-methyl-2-quinolone azo dyes). Such compounds often exist as the hydrazone
  tautomer, and in water as the sulfonate anion. The SMILES here are the neutral
  azo forms, so large errors on those dyes may be a tautomer or protonation
  mismatch, not a failure of the method. Look at them separately.
- Solvent enters only through the PCM response, with a vacuum geometry and no
  vibronic band shape; the computed value is a vertical excitation compared with
  an experimental band maximum.
- The statistics are from a small, narrow sample and are interim.
