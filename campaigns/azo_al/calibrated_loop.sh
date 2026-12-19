#!/usr/bin/env bash
# The calibrated pipeline end to end (docs/pipelines.md): the azo-dyes pipeline's [calibration] steers an active-learning
# loop over the Joung pool, then its best 4 are rescored by a better method in a copy of the same pipeline.
# Needs data_raw/live_pool.smi (README). Every molecule goes through the shared stage store, so a rerun is quick.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
smeltery="$repo/.venv/bin/smeltery"
pipeline="$repo/src/smeltery/prebuilt/azo-dyes/pipeline.toml"
stages="$repo/.cache/stages"
out="${1:-$here/live-calibrated}"

# 1. the loop: method, target, parent and calibration all come from the pipeline
"$smeltery" al run --loop azo-calibrated --config "$pipeline" \
  --pool "$here/data_raw/live_pool.smi" --acquisition ei --seed 0 --iterations 2 --batch 4 \
  --stage-cache "$stages" --out "$out/loop"

# 2. the rescore: the same pipeline, its best 4, by CAM-B3LYP; the reference dyes recalibrate for the new method
"$smeltery" new "$out/rescore" --from azo-dyes --candidates-from "$out/loop" --top 4 \
  --set excited_states.preset=tda-camb3lyp-svp
"$smeltery" run "$out/rescore/pipeline.toml" --out "$out/rescore/run" --stage-cache "$stages"
