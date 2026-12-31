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

## Get it

**The app**, for Windows, Macs with Apple silicon, and Linux. Nothing to install first: it carries its own Python and
engines, and opens on a finished example. [Download it here](docs/install.md#the-app).

**With Python** 3.11 or 3.12, on the same three systems:

```bash
pip install 'smeltery[bench]'
smeltery bench --demo --open
```

Either way you get Bench on a workspace with finished runs in it; no quantum chemistry runs until you ask. A second
`--demo` never overwrites your edits. [docs/install.md](docs/install.md) has the details, including what each system
can and cannot run.

If pip answers `externally-managed-environment`, or your Python is not 3.11 or 3.12, let [uv](https://docs.astral.sh/uv/)
bring its own: `uvx --python 3.12 --from 'smeltery[bench]' smeltery bench --demo --open`.

With Docker instead: `docker compose up --build` in a checkout, then read the sign-in URL from
`docker compose logs bench` ([Docker](docs/bench.md#docker)).

## Quickstart

Rank two analogues of benzoic acid in a two-charge, arginine-like pocket, by copying an example and swapping its chlorine
for a methyl. It computes for about a minute.

**In the app** (or the browser tab `--demo` opened):

1. Choose **Bench** in the sidebar, then **Start from benzoic-rhf**. You get your own copy.
2. Open step 2, **Ligands**. Remove `4-Cl`, then add a candidate named `4-Me` with the SMILES `Cc1ccc(C(=O)O)cc1`.
3. Press **Keep** to save the change, then **Run pipeline**. **Open the result** appears when it finishes.

**Or in a terminal**, after the `pip install` above. A pipeline is one `pipeline.toml` plus the files it reads. If the
demo is still running, leave it and open a second terminal.

```bash
smeltery new my-acids --from benzoic-rhf --drop 4-Cl --add 4-Me="Cc1ccc(C(=O)O)cc1"
smeltery run my-acids/pipeline.toml --plan
smeltery run my-acids/pipeline.toml --out my-acids/run
smeltery bench my-acids --open --port 8766
```

`--plan` checks the pipeline and estimates its cost without computing; you can skip it. The last command opens the result,
on its own port because the demo has 8765. The run prints, among other things:

```
candidate    formula         paired ddE (kcal/mol)  unpaired SEM
4-F          C7H5FO2         +1.7913 ± 0.0628        1.1634
4-Me         C8H8O2          -1.2896 ± 0.0342        1.1536

survivors (keep=1): 4-Me
```

ΔΔE is each analogue's field interaction energy relative to the parent, on paired poses; lower binds better. Fluorine
draws electrons away and weakens binding to the cationic pocket, methyl gives them and strengthens it, in line with
their Hammett σp values. The paired error bars are 19 and 34 times smaller than the unpaired ones. `my-acids/run/` is a
self-contained run directory: the config as it was run, copies of every input, the run record (`run-*.json`) and a
per-SCF log. To edit and run a pipeline in Bench as well, make it with `smeltery new NAME --bench --from ...`, which puts
it in Bench's own workspace.

**Dyes and quenchers** work the same way, ranking by absorption rather than binding: see
[Dyes and quenchers](#dyes-and-quenchers) below.

From here: `smeltery new --list` shows every example and what it needs; `--set` changes any setting by its dotted name
(`excited_states.preset=tda-camb3lyp-svp`); and `--candidates-from RUN --top N` takes the best N of a finished run or
active-learning loop. To start from nothing, `smeltery golden init --out myrun.toml`;
[docs/golden-path.md](docs/golden-path.md) goes from there to a shareable bundle, and
[docs/pipelines.md](docs/pipelines.md) walks one pipeline from a calibrated screen through an active-learning loop to a
rescore with a better method.

### Dyes and quenchers

A pipeline with an `[excited_states]` table instead of a pocket ranks molecules by how close they absorb to a
wavelength you choose, calibrated on dyes you have measured. Nothing below computes anything.

**1. Read a finished dye run first.** `smeltery bench --demo --open` seeds `azo-dyes`: eight azo dyes ranked against
520 nm. Open it and you get each dye's absorption band, the verdict, and a calibration panel. It is worth reading
before you start your own, because it shows the two things that decide whether a dye screen means anything:

- **The verdict is "Does not resolve."** The floor is 49 nm, measured by the run itself, and most of the candidates
  sit inside it. It rejects the dye 143 nm off target and declines to order the rest. A screen that always returns
  a winner is hiding this.
- **Two of its four calibration checks fail**, and the page says which. Four of the eight candidates have no
  close match in the reference set, so their calibration is an extrapolation.

**2. Start your own from it**, with your dye added and your own target wavelength:

```
smeltery new my-dyes --from azo-dyes --add mine="CCN(CC)c1ccc(N=Nc2ccc(C#N)cc2)cc1"
smeltery new my-dyes-620 --from azo-dyes --set excited_states.target_nm=620
smeltery run my-dyes/pipeline.toml --plan
```

`--plan` prints the method, the candidate count and the objective without computing. Put your own measured dyes in
`my-dyes/reference.csv` (`name,smiles,lambda_max_nm`): the floor is measured from them, so the defaults calibrate
against someone else's dyes until you do.

**3. Before you run it, know the cost.** A full run is an estimated 14 to 26 hours and needs up to about 9 GB for one
solve, most of it the geometry optimization each dye needs. Pass `--stage-cache DIR` on any run started from a
terminal, or finished dyes are lost if it stops partway. Bench always passes one.

Two settings decide the quality of the answer, and both are in
[docs/excited-state-campaign.md](docs/excited-state-campaign.md): keep `geometry_optimization = "pbe-svp"` (without it
the error goes from 31 nm to 111 nm and the ranking stops correlating with the lab), and calibrate your method on
your own measured dyes before trusting an order.

### From a checkout

You need [uv](https://docs.astral.sh/uv/), and Node for Bench's interface. ferric installs as a prebuilt wheel, so you
don't need a compiler. Which ferric versions each smeltery was tested against, and a pinned set of ferric, smeltery and
attestation known to work together, are in [docs/compatibility.md](docs/compatibility.md).

```bash
git clone https://github.com/mgoldey/smeltery && cd smeltery
uv sync --extra dev --extra bench
(cd ui && npm ci && npm run build)
uv run smeltery bench --demo --open
```

Every `smeltery` command above works here with `uv run` in front. `uv run --extra gui smeltery gui OUT` opens one run in
a Marimo app instead ([docs/gui.md](docs/gui.md)).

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

`smeltery mcp` serves the screening tools, and the [workflows](docs/workflows.md), to an MCP client. Nothing to install first; the client spawns it through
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
| Rank dyes or quenchers by where they absorb, and choose the settings | [docs/excited-state-campaign.md](docs/excited-state-campaign.md), [docs/tiers/excited_states.md](docs/tiers/excited_states.md) |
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
| Benchmark a method, and the other calculations people script by hand | [docs/workflows.md](docs/workflows.md) |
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

One file is not ours to license: the benchmark example's data (`aconf.toml`, from [GMTKN55](https://github.com/grimme-lab/GMTKN55)) is
under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), which allows any use with credit. The file carries its notice.
