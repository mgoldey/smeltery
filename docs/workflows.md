# Workflows

The calculations people script by hand, as configs `smeltery run` takes. A screen ranks analogues of a parent in a
pocket; these ask something else, so they have no parent, pocket or cut.

| You want to | Section | Example |
|---|---|---|
| Run a method over a benchmark set and see how far off it is | [`[benchmark]`](#benchmark-a-method) | `alkane-benchmark` |
| Optimize geometries with one method after another, each dearer than the last | [`[refine]`](#optimize-through-a-ladder-of-methods) | `conformer-ladder` |
| Find the transition state between a reactant and a product, and what a catalyst does to the barrier | [`[reaction]`](#find-a-reaction-path) | `proton-relay` |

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
| `mmff94` | RDKit's MMFF94, for optimizing a molecule given as SMILES |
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

The geometries and reference values are the ACONF subset of
[GMTKN55](https://github.com/grimme-lab/GMTKN55), (c) 2017 L. Goerigk, A. Hansen, C. Bauer, S. Ehrlich, A. Najibi,
S. Grimme and co-authors, under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/): free to use and share,
commercially too, with credit. If you publish with them, cite Phys. Chem. Chem. Phys. 19, 32184 (2017) and, for the
reference values, D. Gruzman, A. Karton, J. M. L. Martin, J. Phys. Chem. A 113, 11974 (2009). `aconf.toml` carries the
notice; keep it with any copy.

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

## Optimize through a ladder of methods

```toml
campaign = "conformer-ladder"

[molecules]
aminoethanol = "NCCO"

[refine]
levels = ["mmff94", "hf/sto-3g", "pbe-d3bj/def2-svp"]
conformers = 40
window = [8.0, 2.5]
```

Every level starts from the geometries the one before it left, so the expensive method takes few steps from a good
start, and only on what the cheap ones could not rule out. The example takes 2 min 47 s on 4 cores and needs only the
base install:

```
aminoethanol
  MMFF94                    40 in,  12 kept         0.30 A moved on average, 0.1 s
  HF/sto-3g                 12 in,   8 kept     6.6 steps, 0.06 A moved on average, 11.7 s
  PBE-D3BJ/def2-svp          8 in,   7 kept    25.9 steps, 0.12 A moved on average, 154.4 s
```

Then it prints how far above the lowest each survivor stood at every level, and writes the geometries to
`aminoethanol.xyz`, lowest first.

| Key | Default | Meaning |
|---|---|---|
| `levels` | required | cheapest first; `mmff94` only as the first |
| `conformers`, `seed` | 20, fixed | geometries embedded per molecule (RDKit ETKDG) |
| `window` | 10.0 | kcal/mol above the lowest that is passed on: one number, or one for each level but the last |
| `keep` | none | at most this many are passed on |
| `max_steps` | 200 | an optimization that needs more is dropped and named |
| `start`, `charge` | none | an XYZ file of geometries of one molecule or complex, in place of `[molecules]` |

* **What a ladder can get wrong is dropping the best geometry early,** at a level that misjudged it, and nothing after
  the cut can see that. The answer says when a survivor stood close to a window at a cheaper level. In the example one
  stood 2.3 kcal/mol up at HF/STO-3G against a window of 2.5: widen it, or use a better middle level.
* **Two geometries are one conformer** when their interatomic distances agree, mirror images included.
* **A geometry whose bonds changed is dropped and named:** a proton that moved made it another molecule.

## Find a reaction path

```toml
campaign = "proton-relay"

[reaction]
reactant = "reactant.xyz"
product = "product.xyz"
search = "hf/sto-3g"
level = "b3lyp/6-31g(d,p)"

[catalyst]
name = "water"
molecule = "water.xyz"
reactant = "reactant-water.xyz"
product = "product-water.xyz"
```

You draw the two ends, roughly, with the same atoms in the same order. The run finds what is between them, once
without the catalyst and once with it. The example takes 3 min 8 s on 4 cores and needs only the base install:

```
Water lowers the barrier: 46.2 kcal/mol without it, 19.5 with it, counted from the reactant and water together, or
6.0 counted from the two apart (B3LYP/6-31g(d,p)). The reaction energy is +12.7. Each transition state was followed
downhill both ways, to the given reactant and product.
```

The published values at the same level are the same: barriers of 46.2 and 19.5, reaction energies of 12.6 and 10.1, and
13.5 for the water's grip on formamide (R. L. Bell, D. L. Taveras, T. N. Truong, J. Simons, Int. J. Quantum Chem. 63,
861 (1997), Table III).

What it does, for each path:

1. **Guess.** Both ends are optimized at `search`. Then the bonds that are made or broken are driven from one end's
   lengths to the other's in small steps, everything else relaxing, until the energy has passed its top.
2. **Climb.** From that top to the transition state, at `search` and then at `level`. A stationary point
   with any number of downhill directions but one is refused.
3. **Walk down, both ways,** and optimize where that ends up. The run succeeds only when the two geometries reached
   are bonded, atom for atom, as the reactant and product you gave, and are the same isomers. Otherwise it fails and
   says what the transition state does join.

| Key | Default | Meaning |
|---|---|---|
| `reactant`, `product` | required | one XYZ geometry each, same atoms, same order |
| `level` | required | finds the transition state: Hartree-Fock, or a functional without dispersion |
| `search` | `hf/sto-3g` | the cheap method for the guess; `gfn2` works too and suits bigger systems |
| `energies` | none | levels to recompute the barrier with, at the geometries found |
| `charge` | 0 | of the reactant; `[catalyst] charge` is the catalyst's own |
| `max_steps`, `downhill` | 100, 25 | the most steps of an optimization or a climb, and the steps walked down each side |

`[catalyst]` is optional, and needs `molecule` (the catalyst alone) and both ends with it there. Before anything runs,
the ends are checked to hold exactly the uncatalysed end plus the catalyst, so the catalyst comes out as it went in.

The run writes three files for each path: the transition state, the path (reactant, transition state, product and
where the walk down ended), and the scan.

* **A transition state between your two ends, not always the lowest.** Two shapes of the same molecule can lead over
  different ones. Try the ends in other shapes before you trust a barrier; `[refine]` finds them.
* **One step only.** For a mechanism with an intermediate, give each step its own `[reaction]`.
* **Two barriers with a catalyst.** Counted from the reactant and catalyst held together, and from the two apart. The
  higher one is what has to be climbed. In a small basis the second is flattered by basis-set superposition error.
* **Electronic energies.** No zero-point energy, temperature or entropy, and tying up a second molecule costs entropy.
