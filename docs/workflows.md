# Workflows

The calculations people script by hand, as configs `smeltery run` takes. A screen ranks analogues of a parent in a
pocket; these ask something else, so they have no parent, pocket or cut.

| You want to | Section | Example |
|---|---|---|
| Run a method over a benchmark set and see how far off it is | [`[benchmark]`](#benchmark-a-method) | `alkane-benchmark` |

Start from an example and change it:

```sh
smeltery new my-benchmark --from alkane-benchmark
smeltery run my-benchmark/pipeline.toml --plan               # what would run, and how many calculations
smeltery run my-benchmark/pipeline.toml --out my-benchmark/run
```

Each run leaves a run record, the core record, `calcs.jsonl` (one line per calculation) and the config with its input
files, so it re-runs from its own folder. `smeltery inspect my-benchmark/run` prints the answer again. With
`--stage-cache DIR`, every calculation is stored under its engine and build, its task, its settings and its geometry,
and an identical one is never computed twice, in this run or a later one.

An agent runs them through [the MCP server](mcp.md#workflow-tools). Bench has no page for them yet and leaves them out
of its run list.

## Levels of theory

A level is written the way you would say it:

| Written | Runs |
|---|---|
| `gfn2` | GFN2-xTB, through the `xtb` binary |
| `hf/def2-svp` | Hartree-Fock |
| `pbe-d3bj/def2-tzvp` | any functional ferric knows, with `-d3bj` or `-mbd` dispersion when you add it |
| `rimp2/cc-pvdz` | RI-MP2, with the `cc-pvdz-rifit` auxiliary basis |

A basis or functional ferric does not have, or `gfn2` with no `xtb` on PATH, is refused before anything runs.
Closed-shell molecules only. Density functionals are integrated on ferric's `defgrid3`: the default grid of ferric
0.1.0rc15 puts gauche butane 0.48 kcal/mol *below* trans at PBE-D3BJ/def2-TZVP, where the reference is 0.60 above.

## Benchmark a method

```toml
campaign = "alkane-benchmark"

[benchmark]
set = "aconf.toml"
levels = ["pbe/def2-tzvp", "pbe-d3bj/def2-tzvp"]
```

The example takes 99 s on 4 cores and needs only the base install:

```
On aconf (15 entries), PBE/def2-tzvp is off by 0.59 kcal/mol on average; PBE-D3BJ/def2-tzvp is off by 0.07 kcal/mol
on average. PBE-D3BJ/def2-tzvp is the better of the two on this set.
```

Below that it prints every entry's error, the mean absolute and signed errors, the RMSD and the worst case.

* **Each structure is computed at the geometry in the set.** Nothing is optimized, because the reference values belong
  to those geometries.
* **"Better" has to be earned.** Two levels are compared entry by entry, and one is called better only when the mean
  difference in absolute error is more than twice its standard error. Otherwise the answer is that the set cannot tell.
* **A calculation that fails is named,** and the averages say how many entries they cover. A run where nothing
  finished exits 3.

### Your own set

One TOML file holds the geometries and the reference values:

```toml
schema = "smeltery.reference-set/1"
name = "my-set"
title = "What the numbers are"
unit = "kcal/mol"          # or kJ/mol, eV, hartree
source = "Where they were published or measured"

[[structure]]
name = "hcn"
charge = 0
xyz = """
3

H 0.000 0.000 -1.066
C 0.000 0.000  0.000
N 0.000 0.000  1.153
"""

[[structure]]
name = "hnc"
xyz = """
3

H 0.000 0.000 -0.995
N 0.000 0.000  0.000
C 0.000 0.000  1.169
"""

[[entry]]
name = "isomerisation"
reference = 15.0
stoichiometry = { hcn = -1, hnc = 1 }
```

An entry that does not balance, a structure nothing uses, or a set with no `source` is refused.
