#!/usr/bin/env bash
# The live AL loop (README "The live loop"): smeltery al run with the azo-dyes prebuilt's tier on the Joung pool.
# Needs data_raw/live_pool.smi (README). Shares the stage store with scripts/build_prebuilt.py.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
exec "$repo/.venv/bin/smeltery" al run \
  --loop azo-live --reference-name meo-btz-nme2 \
  --reference-smiles "COc1ccc2nc(N=Nc3ccc(N(C)C)cc3)sc2c1" \
  --pool "$here/data_raw/live_pool.smi" --acquisition ei --seed 0 \
  --iterations 4 --batch 4 \
  --quantity lambda_max_nm --target-value 520 \
  --excited tda-b3lyp-svp --solvent dichloromethane --n-roots 12 --n-conformers 1 --conformer-seed 7 \
  --geometry-optimization pbe-svp --band first --f-bright 0.1 \
  --stage-cache "$repo/.cache/stages" \
  --out "${1:-$here/live}"
