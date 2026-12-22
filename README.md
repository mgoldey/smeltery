# smeltery

[![test](https://github.com/mgoldey/smeltery/actions/workflows/test.yml/badge.svg)](https://github.com/mgoldey/smeltery/actions/workflows/test.yml)
[![PyPI](https://img.shields.io/pypi/v/smeltery)](https://pypi.org/project/smeltery/)
[![Python](https://img.shields.io/pypi/pyversions/smeltery)](https://pypi.org/project/smeltery/)
[![License: MIT OR Apache-2.0](https://img.shields.io/badge/license-MIT%20OR%20Apache--2.0-blue)](#license)

A tiered screening funnel for biochemical systems that ranks only what it can resolve, and
**Bench**, the local web app you read and run it from.

You give smeltery a lead compound and its analogues. It runs them through tiers of increasingly
expensive physics, keeps only the candidates that are measurably better, and says "unranked"
when two of them are within each other's uncertainty. It is for computational chemists who want
a ranking they can defend, and for the bench chemists who read the result. It runs on the
[ferric](https://github.com/mgoldey/ferric) quantum-chemistry engine.

It is the middle layer of a three-repository stack: [ferric](https://github.com/mgoldey/ferric)
computes, smeltery applies it to screening, and [attestation](https://github.com/mgoldey/attestation)
checks what was run, reading the run record smeltery writes. See the [stack overview](docs/stack.md).

![Bench's Results page for a run whose cut cannot separate its candidates: a paired ddE forest plot with tie groups, and the verdict "Does not resolve"](docs/img/bench-results.png)

*Bench's Results page on a small fixture run. The verdict is "Does not resolve": 4-Cl and 4-Br
share a tie group, so the cut refuses to order them.*

## 60-second demo

No quantum chemistry runs. This seeds a Bench directory with finished example runs and opens one.
From a source checkout, build the UI once first (needs Node); `pip install 'smeltery[bench]'`
ships it prebuilt.

```bash
(cd ui && npm ci && npm run build)
uv run --extra bench smeltery bench --demo --open
```

`--demo` copies all six prebuilt pipelines, each with its inputs and a finished run, into your
per-user Bench directory and opens on the `benzoic-rhf` run. It is idempotent: a second `--demo`
never overwrites your edits. Add a `ROOT` argument to use another directory. Details in
[docs/bench.md](docs/bench.md).

No Node or Python setup: `docker compose up --build`, then read the sign-in URL from
`docker compose logs bench` ([Docker](docs/bench.md#docker)).

## Quickstart

You need Linux x86_64, Python 3.11 or 3.12, and [uv](https://docs.astral.sh/uv/). ferric
installs as a prebuilt wheel from PyPI, so you don't need a compiler. Which ferric versions each
smeltery was tested against, and a pinned set of ferric, smeltery and attestation known to work
together, are in [docs/compatibility.md](docs/compatibility.md).

```bash
git clone https://github.com/mgoldey/smeltery && cd smeltery
uv sync --extra dev
```

**1. Check the install (about 1 s, no SCF).** `--plan` builds the poses and the pocket and
estimates the cost. It runs no quantum chemistry.

```bash
uv run smeltery run examples/mwe_benzoic.toml --plan
```

It should end with `plan OK (no SCF run)` and an `input_digest`.

**2. Run the example (about 7 min on one core).** This runs benzoic acid and two
para-substituted analogues in a two-charge, arginine-like pocket. That's 6 paired poses per
candidate at RHF/STO-3G.

```bash
OPENBLAS_NUM_THREADS=1 uv run smeltery run examples/mwe_benzoic.toml --out out/benzoic
```

```
candidate  formula                paired ddE  unpaired SEM
benzoic    C7H6O2        +0.0000 ± 0.0000 kcal/mol             -
4-F        C7H5FO2       +1.7913 ± 0.0628 kcal/mol        1.1634
4-Cl       C7H5ClO2      +5.0337 ± 0.1272 kcal/mol        1.1004

cut (keep=1, z=2): survivors=['4-F'] | groups: [['4-F'], ['4-Cl']]
```

ΔΔE is each analogue's field interaction energy relative to the parent, on paired poses.
Electron-withdrawing substituents weaken binding to the cationic pocket, so Cl ranks worse
than F, in line with their Hammett σp values. The paired error bars are 9–19× smaller than
the unpaired ones. `out/benzoic/` is a self-contained run directory: the config as it was
run, copies of every input, the run record (`run-*.json`) and a per-SCF log.

**3. Look at it in a GUI (optional).** Both open in your browser.

- **`smeltery gui`** opens one run in a Marimo app: the ΔΔE forest plot with tie groups, a grid
  for keep/drop decisions, each analogue pose overlaid on the parent's in Mol\*, side-by-side
  runs, and a config builder. It needs only the `gui` extra. More in [docs/gui.md](docs/gui.md).

  ```bash
  uv run --extra gui smeltery gui out/benzoic
  ```

- **`smeltery bench`** is a workspace for every run under a directory, and the place to build a
  pipeline from nothing: copy one of six working pipelines, start from your own parent and
  analogues, choose a PDB for the active site, see what an edit will cost, and run it. In a
  source checkout, build its UI once first (needs Node). More in [docs/bench.md](docs/bench.md).

  ```bash
  (cd ui && npm ci && npm run build)
  mkdir work && uv run --extra bench smeltery bench work --open
  ```

**4. Start your own pipeline.** A pipeline is one `pipeline.toml` plus the files it reads. Start from
one that works and change it; `smeltery new` copies it (comments kept) and checks the result.

```bash
uv run smeltery new --list                                    # the six prebuilts and what each needs
uv run smeltery new my-acids --from benzoic-rhf \
    --add 4-Me="Cc1ccc(C(=O)O)cc1" --drop 4-Cl --set cut.keep=1
uv run smeltery run my-acids/pipeline.toml --plan             # checks it, computes nothing
uv run smeltery run my-acids/pipeline.toml --out my-acids/run
```

`--set` changes any setting by its dotted name (`excited_states.preset=tda-camb3lyp-svp`), `--add` and
`--drop` edit the candidates, and `--candidates-from RUN --top N` takes the best N of a finished run or
active-learning loop. Bench's **Start here** does the same from the browser. To start from nothing,
`uv run smeltery golden init --out myrun.toml`; [docs/golden-path.md](docs/golden-path.md) goes from
there to a shareable bundle, and [docs/pipelines.md](docs/pipelines.md) walks one pipeline from a
calibrated screen through an active-learning loop to a rescore with a better method.

### Troubleshooting

The common failures (ferric compiling or missing wheels, `smeltery bench` exiting 2, `smeltery gui`
not finding a run, thrashing SCFs, exit codes 0/2/3/4 and `--force`) are in
[docs/troubleshooting.md](docs/troubleshooting.md), with the messages as the code prints them.

Contributing: `uv run pre-commit install` activates the local gate, and [AGENTS.md](AGENTS.md) covers the
tests and the other checks.

## What it does differently

- **Compares differences, never totals.** Total energies scale with molecular size, so
  ranking analogues with different formulas by total energy is meaningless. smeltery ranks
  a *paired* ΔΔE against the parent compound, and refuses to rank totals across formulas.
- **Pairs poses.** Each analogue pose *i* is built on parent pose *i*, so pose-to-pose noise
  cancels.
- **Admits when it can't tell.** If two candidates are within each other's uncertainty, the
  cut reports a tie, or "unranked", instead of an order.
- **Records provenance.** Every run writes a JSON record with the exact ferric commit, the
  settings and an input digest.
- **Lets a model choose, not decide.** `smeltery al run` closes an active-learning loop: an external
  model proposes the next batch, smeltery scores it through the same funnel, and the scores with
  their uncertainty go back to the model ([docs/active-learning.md](docs/active-learning.md)).

## How it works

A run is a pipeline of tiers. Each tier is a measurement with a stated cost and a stated claim
about what it may rank; the cheap ones go first.

1. **Poses.** `PairedPoses` builds an ensemble of parent poses (or takes docked ones). Each
   analogue pose *i* is built on parent pose *i*, with the shared core copied exactly, so pose
   noise cancels.
2. **Measure.** `FieldInteraction` computes each pose's interaction energy with the pocket's
   point-charge field. The difference from the parent is the paired ΔΔE.
3. **Cut.** The cut ranks candidates by mean paired ΔΔE, with its standard error and an explicit
   systematic floor. Candidates it cannot separate form a tie group with no internal order, and
   the verdict says so.

Optional gates (parity, PoseBusters, MMFF strain) either pass every candidate or stop the run;
only the paired-ΔΔE cut removes candidates. See [docs/tiers/index.md](docs/tiers/index.md) for
each tier, [docs/tiers/paired_poses.md](docs/tiers/paired_poses.md) for the pairing, and
[docs/worked-example.md](docs/worked-example.md) for one pipeline from its config to its numbers.
Configs that add DFT, docking or a prepared target one section at a time are in
[docs/configs.md](docs/configs.md).

## Use it from Claude

`smeltery mcp` serves four screening tools to an MCP client. Nothing to install first; the client spawns it through
`uvx` (or `pipx run`). smeltery 0.1.0 on PyPI predates the server, so for now it installs from git:

```bash
claude mcp add smeltery -s user -e SMELTERY_ROOT=/data/smeltery \
  -- uvx --python 3.12 --from 'smeltery[mcp,attestation] @ git+https://github.com/mgoldey/smeltery' smeltery mcp
```

[docs/mcp.md](docs/mcp.md#install-with-uvx-or-pipx-and-wire-it-into-claude) has the Claude Desktop config that wires
smeltery and [attestation](https://github.com/mgoldey/attestation) together, so attestation can check the runs smeltery writes.

## Documentation

| To... | Read |
|---|---|
| Walk one pipeline from its config to its numbers | [docs/worked-example.md](docs/worked-example.md) |
| Go from a target to a shareable result | [docs/golden-path.md](docs/golden-path.md) |
| Start a pipeline from another, change it, calibrate it, chain it into active learning and a rescore | [docs/pipelines.md](docs/pipelines.md) |
| See what each tier computes, costs and may claim | [docs/tiers/index.md](docs/tiers/index.md) |
| Use the Bench web app | [docs/bench.md](docs/bench.md) |
| See how Bench is built (ports and adapters, the task supervisor) | [docs/architecture.md](docs/architecture.md) |
| See who Bench is for and the path each person takes | [docs/user-flows.md](docs/user-flows.md) |
| Use the Marimo GUI | [docs/gui.md](docs/gui.md) |
| Export runs as Parquet or Arrow | [docs/dataset-export.md](docs/dataset-export.md) |
| Plug in structure, docking, scoring or potential providers | [docs/providers.md](docs/providers.md) |
| Add DFT, docking or a target from a PDB id to a config | [docs/configs.md](docs/configs.md) |
| Run long work under Temporal, with the task dashboard | [docs/temporal-runs.md](docs/temporal-runs.md) |
| Submit a run and come back for it (`smeltery submit/status/cancel/result`) | [docs/jobs.md](docs/jobs.md) |
| Drive a screen from an agent (MCP: `smeltery mcp`) | [docs/mcp.md](docs/mcp.md) |
| Wire smeltery and attestation into Claude Code or Desktop | [docs/mcp.md](docs/mcp.md#install-with-uvx-or-pipx-and-wire-it-into-claude) |
| Run an active-learning loop (`smeltery al run`) | [docs/active-learning.md](docs/active-learning.md) |
| Set up optional environments (OpenMM, ML potentials) | [docs/environments.md](docs/environments.md) |
| See the trivial-limit checks the funnel must pass | [docs/correctness.md](docs/correctness.md) |
| Check measured limits | [docs/limits.md](docs/limits.md) |
| See which ferric versions work, or install a pinned ferric + smeltery + attestation set | [docs/compatibility.md](docs/compatibility.md) |
| See how ferric, smeltery and attestation fit together | [docs/stack.md](docs/stack.md) |
| Fix an error message | [docs/troubleshooting.md](docs/troubleshooting.md) |
| Look up a term (ddE, floor, tie group, rung) | [docs/glossary.md](docs/glossary.md) |
| Check tool and data licences | [docs/licensing.md](docs/licensing.md) |

## Status

This is an early working example. The tier protocol, the paired-ΔΔE funnel, the
resolution-aware cut, the run record, the golden path, Bench, the dashboard and the Temporal
task layer all work end to end.

- Vina docking supports flexible receptor sidechains. Scores are an empirical ranking
  heuristic, not binding free energies.
- A force-field tier exists: MMFF in core, and OpenMM + OpenFF in an optional conda
  environment.
- `smeltery.tiers.Qmmm` is a single-point QM/MM tier with a real covalent cut. It needs
  ferric ≥ 0.1.0rc7 and has no geometry optimization yet.
- Only one stage is ranked (`FieldInteraction`), because its systematic floor is still
  unmeasured.
- The config must state `[cut] floor` explicitly until that floor is measured, and the run
  record notes it.

Measured limits, with sizes and sources: [docs/limits.md](docs/limits.md).

## License

Licensed under either of [MIT](https://github.com/mgoldey/smeltery/blob/main/LICENSE-MIT) or [Apache-2.0](https://github.com/mgoldey/smeltery/blob/main/LICENSE-APACHE), at your option.
