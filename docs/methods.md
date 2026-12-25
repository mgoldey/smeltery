# Adding a method

A method is declared once, as a `MethodSpec` in the registry (`src/smeltery/methods/__init__.py`). Everything that
used to list methods by hand is derived from `registry()`.

## The registry

`MethodSpec` is a frozen dataclass. `key`, `label`, `rung` and `role` are required; the rest have defaults.

| Field | Meaning |
|---|---|
| `key`, `label` | the method's id and its display name |
| `rung`, `role` | its place in the hierarchy (`smeltery.methods.catalog.RUNGS`, `ROLES`); an unknown one is refused at `register` |
| `step` | which step of the pipeline drawing holds it: one of `active_site`, `ligands`, `poses`, `checks`, `measure`, `cut` |
| `slot` | the execution slot it fills (below), or `None` for a stage whose code lives in `smeltery.planning` |
| `section` | its config table, `[section]` |
| `knobs` | a dataclass whose init fields are the section's keys (a tier's own class, so defaults cannot drift) |
| `params` | typed knobs for a form (`smeltery.methods.catalog.Param`); derived from `knobs` when empty |
| `file_knobs` | knobs that name input files, so staging copies them (each must be among the knobs) |
| `tier` | the tier it runs |
| `required`, `exclusive` | every pipeline needs it; or the keys of methods it cannot be used beside |
| `wired`, `order`, `why_unwired` | `smeltery run` executes a wired method at `order`; an unwired method has no order and states why |
| `hook` | an object implementing the slot's protocol |
| `needs`, `provides` | artefacts (`receptor`, `field`, `parent_poses`, `poses`, `dE_int`, `survivors`) |
| `gate_key` | the `[gates]` key that switches it on |
| `measures`, `ranks_on`, `rank_evidence` | the quantity its tier produces (the rigour axis); what a cut may rank on, `None` for a gate; and the measured correlation behind that |
| `summary`, `extras`, `implicit` | catalog text and metadata |
| `validate` | `validate(cfg)` replaces the generic section check; called for every config, present or not; raises `smeltery.config.ConfigError` |
| `cost_model`, `memory_model` | callables returning a sentence for `--plan` and the catalog |

`__post_init__` refuses: an unknown slot or step; a hook without a slot, or without a section, or that does not
implement the slot's protocol; a wired method without an order (or an unwired one with one); a file knob that is not a
knob. `register(spec)` additionally refuses a key already registered, a section or gate key already used by another
method, and anything the catalog would refuse. `unregister(key)` removes a registration (a test's dummy method).

### The slots

A hook runs when the method's section is in the config (or its gate is switched on). All protocols are
`runtime_checkable`.

| Slot | Protocol | Gives |
|---|---|---|
| `pose_source` | `parent_poses(cfg, parent, ctx) -> list[Pose]` | the parent's poses; analogues are paired to them |
| `candidate_poses` | `candidate_poses(cfg, candidates, parent, ctx) -> tier` | the pose stage for EVERY candidate, in place of the common-core pairing |
| `field_source` | `field(cfg, parent, ctx) -> list[PointCharge]` | the pocket's point charges, in the poses' frame |
| `measure` | `tier(cfg) -> tier` | the tier that measures dE_int |
| `analysis` | `run(plan, rec, ctx) -> dict` | runs after the measurement; the dict is merged into `results[key]` |

At most one active method per `pose_source`, `candidate_poses`, `field_source` and `measure` slot is allowed (the
config is refused otherwise); any number of analyses run. A builtin with `hook=None` keeps its own code path in
`smeltery.planning`.

A `pose_source` gives the PARENT's poses, and `[poses]` (`PairedPoses`) then pairs the analogues to them by copying
the common core. A `candidate_poses` method instead places every candidate itself and **replaces** that pairing
stage, so it can pair molecules that share no core. The two are mutually exclusive, and so is `candidate_poses` with
`[docking]`; `[structure]` beside a `candidate_poses` method supplies only the field and receptor, and does not dock.
Either way every candidate ends with the same number of poses in the same index order, which is what
`funnel.paired_delta` pairs on, and `smeltery.planning.build_plan` refuses the run if that does not hold.

An analysis that re-measures under other fields (`--temporal` support) also defines `extra_fields(plan, ctx) ->
{model: [PointCharge]}` and `summarize(plan, rec, measured) -> dict`, and optionally `extra_models(cfg)` to count SCFs
at `--plan`; see [temporal-runs.md](temporal-runs.md) and `[charge_sensitivity]` below.

## Reading what a method accepts

`smeltery methods` prints every registered method as a commented TOML block: its config section, every knob with
its type, default and help, what it needs and provides, which methods it is refused beside, and any extra it needs
installed. The text is derived from the registration, so it cannot drift from the code.

```bash
smeltery methods                                 # all of them, in execution order
smeltery methods --only field_interaction        # one
smeltery methods --out docs/methods/             # index.toml plus one file per method
```

Each block is valid TOML and is meant to be pasted into a pipeline config: a knob that must be set is already
there, one that is optional is a comment. For a whole config built this way, see
[worked-example.md](worked-example.md).

## Discovery

Every module in `smeltery/methods/` (other than `builtin` and names starting `_`) that defines `register_methods()` is
imported and called, in name order after the builtins, the first time `registry()` is used. Adding a method is
adding a module there: there is no list to edit.

## What derives from a registration

- **the catalog** (`smeltery.methods.catalog`, re-exported as `smeltery.gui.catalog`): the palette, forms and the `catalog_json` a GUI draws;
- **the execution order** (`execution_order()`: wired methods by `order`, ties by registration) and **the steps** of
  the pipeline drawing (`smeltery.gui.pipeline`, `smeltery.gui.steps`);
- **the CLI's top-level keys and section validation** (`smeltery.cli`): a section is a table whose keys are the
  knobs, and an `exclusive` method's section is refused beside its partner;
- **input staging** (`smeltery.run_inputs`): each `file_knobs` file is copied under `OUT/inputs/`.

**A hook method's section enters the input digest.** For each active method with a hook, its section is added to the
run's inputs, with every file knob replaced by the file's sha256 (so a staged copy digests the same). Changing a knob
changes the digest. Builtins carry no hook, so configs that use only builtins keep their digests.

## A worked example

(For the methods below in a whole running pipeline, see
[worked-example.md](worked-example.md).)

A method that adds a count to the record. It is an `analysis`, so it fills a slot but changes no measurement:

```python
# src/smeltery/methods/pose_tally.py
from __future__ import annotations

from dataclasses import dataclass

from . import MethodSpec, register


@dataclass(frozen=True)
class PoseTallyKnobs:
    per_candidate: bool = True


class PoseTally:
    """The `analysis` hook: runs after the measurement, returns a dict merged into results["pose_tally"]."""

    def run(self, plan, rec, ctx: dict) -> dict:
        k = PoseTallyKnobs(**plan.cfg["pose_tally"])
        n = {c.name: len(c.poses) for c in plan.candidates}
        return {"n_poses": n if k.per_candidate else sum(n.values())}


def register_methods() -> None:
    register(
        MethodSpec(
            "pose_tally",
            "Pose tally",
            "check",
            "recorded",
            step="measure",
            slot="analysis",
            section="pose_tally",
            knobs=PoseTallyKnobs,
            order=160,
            hook=PoseTally(),
            summary="Records how many poses each candidate carries.",
        )
    )
```

Then `[pose_tally]` in a config runs it, and `results.pose_tally` holds the dict. The shipped methods follow the same
shape: `methods/bound_pose.py` (a `pose_source` with `file_knobs`, `exclusive`, `validate` and typed `params`) and
`methods/charge_sensitivity.py` (an `analysis` with `validate` and a re-measuring interface). A knob that names a file must be listed in `file_knobs`, or the file is neither staged nor in the digest. Run the
tests for the files you touch (see `AGENTS.md`).

### Registering from outside the package

Methods have no entry-point group yet (providers do: `smeltery.providers`), so an out-of-tree method cannot be
discovered by installing it. Its module must call `register()` itself, at import time or from a function the host
program calls, and `unregister()` removes it again (what a test does in a finalizer). Discovery of `methods/*.py`
modules is for in-tree methods only.

```python
from __future__ import annotations

from dataclasses import dataclass

from smeltery.methods import MethodSpec, register, unregister


@dataclass(frozen=True)
class EchoKnobs:
    label: str = "hello"
    repeat: int = 2


class Echo:
    """The `analysis` hook: its dict is merged into results["echo"]."""

    def run(self, plan, rec, ctx: dict) -> dict:
        k = EchoKnobs(**plan.cfg["echo"])
        return {"text": k.label * k.repeat}


ECHO = MethodSpec(
    "echo",
    "Echo",
    "check",
    "recorded",
    step="measure",
    slot="analysis",
    section="echo",
    knobs=EchoKnobs,
    order=170,
    hook=Echo(),
    summary="Repeats a label; a third-party method in its smallest form.",
    cost_model=lambda: "negligible: no SCF",
)


def install() -> None:
    register(ECHO)


def uninstall() -> None:
    unregister("echo")
```

After `install()`, `echo` is in the catalog, the execution order, the CLI's top-level keys, `smeltery methods` and the
Bench Methods tab (`GET /api/methods`), where its settings and defaults come from `EchoKnobs` and a workspace default
can be set with `PUT /api/methods/echo`. `tests/bench/test_methods_api.py` runs this block and checks exactly that.

## `[bound_pose]`: the parent's poses from a bound conformer

`methods/bound_pose.py`. A `pose_source` in the `geometry` rung, step `poses`, order 25, `exclusive` with docking
(and refused beside `[structure]`, which docks). It gives the parent's poses from an experimental structure's ligand
instead of ETKDG or docking.

```toml
[bound_pose]
file = "conf_00_cryo_em.xyz"   # required
seed = 20261005                # required
n_poses = 4
jitter_deg = 15.0
jitter_ang = 0.5
skip_first = 0
```

| Knob | Default | Meaning |
|---|---|---|
| `file` | required | XYZ of the parent as bound, in the field's frame, hydrogens included (heavy atoms from the structure, hydrogens placed by any tool). A file knob: staged under `OUT/inputs/` and its sha256 is in the input digest |
| `seed` | required (int >= 0) | seeds the parent's rigid jitters |
| `n_poses` | 6 (int >= 1) | parent poses kept: the bound conformer plus `n_poses - 1` jitters |
| `jitter_deg` | 15.0 (>= 0) | largest random rotation, degrees, about the centroid |
| `jitter_ang` | 0.5 (>= 0) | largest random shift, angstrom |
| `skip_first` | 0 (int >= 0) | leading poses built and then dropped before pairing |

Pose 0 is the conformer, relabelled to the atom order of the parent SMILES and otherwise unaltered; poses 1.. are
seeded rigid jitters of it. The analogues are then paired to these poses by `[poses]`, exactly as to docked ones (the
MCS core copied from parent pose i).

**Two seeds.** `[bound_pose] seed` draws the parent's jitters. `[poses] seed` seeds the analogues' substituent
embeddings. They are independent; the danuglipron example used 20261005 for both.

**`skip_first`.** The hook builds `n_poses + skip_first` poses and drops the first `skip_first`, so `n_poses` are kept
and the dropped ones are never paired, embedded or relaxed. It sets `[poses] n_poses` (overwriting a value there, so
the record states the count paired) and, when `skip_first` is non-zero, `[poses] first_pose_index = skip_first`, so
each kept analogue pose embeds with the seed it had in the undropped ensemble. Setting `first_pose_index` yourself to
something else is refused. `skip_first = 1` drops the bound conformer itself.

## `[given_poses]`: every candidate's own pose, paired by one shared rigid motion

`methods/given_poses.py`. A `candidate_poses` method in the `geometry` rung, step `poses`, order 26, `exclusive` with
`[docking]` and `[bound_pose]`. It **replaces** the `[poses]` common-core pairing: no MCS is searched and no atom is
copied between molecules, so an analogue that shares no core with the parent can still be measured.

```toml
[given_poses]
file = "ligands.sdf"       # one 3-D record per candidate, matched by record name
seed = 7                   # draws the shared rigid motions; no default
n_poses = 6                # the given conformer plus n_poses - 1 shared motions
jitter_deg = 15.0
jitter_ang = 0.5
pivot = "parent_centroid"  # or "all_centroid"
```

**Why it exists.** `PairedPoses` copies the maximum common substructure from the parent's pose, which needs a common
core. A **topology change** — an analogue that deletes or inserts a linker atom — has none, and forced onto the
parent's core it is placed one bond out and clashes with the receptor. Measured on PLB cdk8 `lig_28`, which deletes an
amide carbonyl: 2.93 Å from the receptor in its own crystal pose, but failing PoseBusters'
`minimum_distance_to_protein` in 5 of 6 core-copied poses.

**What "paired" means here.** Pose 0 is each candidate's conformer as supplied. Pose *k* applies one rigid motion —
the same rotation and translation about one shared pivot — to every candidate, so what parent and analogue share (the
field, the displacement) still cancels in the difference. This is the pairing the PLB studies used
([plb_plan.md](benchmarks/plb_plan.md) section 3.2, `scripts/run_plb_ddE.py`), and the rng draw is the same, so those
series reproduce through the pipeline.

**A different quantity from `[poses]`.** `settings()` reports `pairing = "shared_rigid_motion"`, which enters the
input digest, so a shared-motion run cannot collide with a core-copied one. A core-copied ΔΔE and a shared-motion ΔΔE
must not be compared. The `[poses]` core-copy knobs (`min_core_heavy`, `mcs_timeout_s`, `relax_unmapped`,
`analogue_poses_given`, `first_pose_index`) play no part here and setting them is refused rather than ignored.

**The supplied records.** Each must be in the atom order of `AddHs(MolFromSmiles(...))` of that candidate's SMILES;
that is checked, because a permuted record would pair the wrong atoms. A missing candidate, a record with no
conformer and a wrong atom order are each refused by name. A supplied conformer is never relaxed.

**Because the motion is shared**, a pose that moves the set into the receptor fails the gate at the *same* pose index
for every candidate. Choosing a seed whose poses all clear the receptor is a geometry choice; declare it (and the
audit behind it) rather than trying seeds until the numbers look better.

## `[charge_sensitivity]`: the measurement repeated under another pocket charge model

`methods/charge_sensitivity.py`. An `analysis` in the `ab_initio` rung, step `measure`, order 150. The same pocket
file is charged again by pdb2pqr with `--ff=<model>` (same file, cutoff, centre and water choice; only the force field
differs), every pose of every candidate is measured again with the plan's own tier in that field, and the
disagreement with the primary measurement is reported. This documents the mechanism; the shipped docs make no claim
about a measured sensitivity.

```toml
[charge_sensitivity]
models = ["CHARMM"]
```

`models` is a non-empty list of distinct pdb2pqr force fields from `AMBER, CHARMM, PARSE, TYL06, PEOEPB, SWANSON`
(default `["CHARMM"]`), excluding the force field the primary pocket is charged with (the default of `load_pocket`).
The pocket must be one pdb2pqr charges: `[pocket] file` ending in `.pdb`, or `[structure]`; point-charge sites and a
`.pqr` carry no force field to swap and are refused. All of this is checked before any SCF runs. It needs pdb2pqr on
PATH.

Interface (the Temporal runner uses the first three; `run` is the serial path):

- `extra_models(cfg)`: the model names, without running pdb2pqr (so `--plan` can count SCFs: poses x candidates x
  (1 + models));
- `extra_fields(plan, ctx)`: `{model: the pocket re-charged}`, each a `PocketField` whose provenance records the force
  field; it raises if the primary field is not a pdb2pqr-charged `.pdb`, the file's digest changed, or pdb2pqr fails;
- `summarize(plan, rec, measured)`: `measured[model][candidate]` is that candidate's per-pose dE_int under the model
  (`None` for a failed or dropped pose). Returns, per model, `paired_ddE` (per analogue: `primary`, `model`, `delta`,
  `n`), `sign_flips`, `spearman`, `floor`, `n`, `dropped_poses`, `parent_dropped_poses`, `n_dropped`, `excluded` and
  `per_pose`. Poses are dropped pairwise: a pose missing on either side (or for the parent on either side) is dropped
  from both. With fewer than two analogues left the entry says why (`note`) instead of giving a statistic;
- `run(plan, rec, ctx)`: per model, its field, then every pose under it serially, then `summarize`. The result is
  merged into `results.charge_sensitivity`.

**Failures are recorded only when expected.** A field that cannot be built for an expected reason (pdb2pqr exiting
non-zero or missing, an unreadable pocket file, or the `ValueError`s `extra_field` raises by design) is recorded as
`{"error": ..., "stage": "field"}` for that model. An SCF that does not converge (`RuntimeError`) is recorded as a
`None` pose with its error under `failures`, and is not retried. Any other exception is a bug and propagates with its
traceback; it is not recorded as a measured outcome.

Its extra SCF lines go to `calcs.jsonl` with `field_model` set to the model name (and their `rung`), and the record
keeps only their count (see [bench.md](bench.md#provenance-and-lineage)). Under `--temporal` the extra field legs
share the vacuum leg with the primary field ([temporal-runs.md](temporal-runs.md)).

## `[field_clash]`: no pose atom inside a pocket charge (G10, on by default)

`gates.field_clash_distances`, run by `planning._check_field_clash` after the pocket and before PoseBusters. An
`implicit` gate: it always runs, and `[field_clash]` only tunes it.

```toml
[field_clash]
min_distance_ang = 1.0   # default; closest allowed atom-to-charge distance
on_clash = "raise"       # or "drop"
enabled = true           # false switches it off; the record then says it was off
```

**Why it exists.** A point-charge field has no Pauli repulsion. A pose with an atom inside a charge does not fail: it
converges cleanly to a density polarized into a Coulomb well and returns a large spurious dE_int, and nothing
downstream objects. Measured on PLB cdk8 with the parent never placed in the pocket (poses at the coordinate origin,
0.35-1.28 A from a charge): dE_int of +47 and -211 kcal/mol, all six analogues agreeing to 0.8 kcal/mol on the -211
pose, because the pairing cancels the common term and leaves the noise. Crystal ligands measure 1.89-2.06 A (lig_28,
lig_39, lig_19); 1.0 A is "inside a charge" (`pocket.check_reference_pose`) and is the default, which catches gross
overlaps (0.35-0.6 A) and leaves ordinary close contacts alone. A system with a crystal control can state a stricter
limit: the PLB cdk8 paired run uses 1.5 A.

**`raise`** stops the run (exit 3) naming every offending pose and candidate with its distance, and leaves the
distances in `gates.json`. **`drop`** removes a clashing pose INDEX from every candidate, because pose *i* of each
candidate is paired with pose *i* of the parent: dropping one candidate's pose would unpair it. Which indices went is
recorded in `results["gates"]["field_clash"]` with every closest approach. If no index survives it raises. `smeltery
run` records the gate even when it is switched off.

**What it does not check.** A distance to a charge site, not a van der Waals contact: a pose can pass and still be
sterically poor. It does not know whether the parent is in the right pocket; an unplaced parent at the origin fails
it only because the origin happens to be inside the protein.

## `[pocket_relax]`: pocket-aware relax of the substituent (the relax ladder)

`pocket_relax.relax_pose_in_pocket`, run by `planning._relax_in_pocket` after the pocket and before the clash gate.
Opt-in: present only when the section is in the config.

```toml
[pocket_relax]
wall_ang = 1.75          # default; free atoms closer than this to a charge site are penalized
k_kcal_per_ang2 = 100.0  # default stiffness
xtb = false              # tier 2: continue with GFN2-xTB in the field (needs the xtb binary)
xtb_max_iter = 300       # L-BFGS iterations per pose in tier 2
xtb_workers = 4          # poses relaxed in parallel in tier 2, one single-threaded xtb process each
```

`PairedPoses(relax_unmapped=True)` relaxes the new substituent in vacuum, so in a tight site it can land inside the
protein. Measured on PLB cdk8 with the parent at its crystal pose: lig_28 and lig_30 sat 1.43 and 1.28 A from a
charge at the unjittered pose, so G10 refused every pose index they take part in. This stage minimizes MMFF94 plus a
flat-bottomed quadratic wall, `0.5 k (wall - d)^2` for each free atom and charge site closer than `wall`, with the
common core held bit for bit where the parent pose put it. With it, lig_28 and lig_30 clear G10 at the crystal pose.

**Limits.** The core is fixed, so it cannot rescue a core that already clashes (the parent's own jitter); it is a
steric floor, not a binding model; the wall is uniform in the element, because the field carries charge sites and no
element. It needs the paired `[poses]` pairing (the core map is what is held fixed) and is refused beside
`[given_poses]`. Set `wall_ang` a margin above `[field_clash] min_distance_ang` so a pose that finishes on the wall
still passes.

**Tier 2 (`xtb = true`).** Continues from the tier-1 geometry with the same free atoms and the same fixed core, but
the energy is GFN2-xTB in the pocket's point-charge field plus the same wall (`pocket_relax.relax_pose_xtb`).
GFN2 sees the substituent's electronic structure, which MMFF94 cannot, and the field's force on it, which MMFF94 does
not; xtb returns that force with the gradient, checked against finite differences in `tests/test_xtb_relax.py`.
A point-charge field has no repulsion for xtb either, so the wall stays, and it is **soft against a full charge**: a
+1 site pulls an oxygen to inside the wall's edge (about 1.35 A with `wall_ang = 1.75`, `k = 100` in the unit test),
so tier 2 can leave a pose closer to a site than tier 1 did. The record keeps tier 2's closest approach, so check it
against `[field_clash] min_distance_ang`; G10 stays the judge of whether a pose is usable. Not converged in
`xtb_max_iter` is a stage error, not a silent partial relax. xtb is a pinned external binary (6.7.x), recorded in
the plan inputs by version, and the run refuses to start tier 2 without it. Cost is about 0.3 s per energy and
gradient at 1100 charges, times the iterations, per pose.

The record keeps, per candidate and pose, the closest approach before and after, the MMFF94 energy before and after,
and the wall energy left; with tier 2, the same under `xtb` with the GFN2 energies in the field.

## `[baseline]`: the baseline control

`methods/baseline.py`, statistics in `baseline.py`. An `analysis` in the `empirical` rung, step `cut`, order 160. Off unless the section is in the config: then the run, its digest and its record bytes are exactly what they were without the method. On, it runs after the cut, reads `results.paired_ddE`, and writes `results.baseline` and nothing else.

```toml
[baseline]
labels = "labels.csv"     # optional; name,value per analogue, the sign of ddE (higher = worse binding)
logp = true               # Crippen logP of each analogue (default true)
mmgbsa = false            # MM/GBSA ddG, only if its packages are installed
mmgbsa_file = "mm.csv"    # or ddG_MM per analogue computed elsewhere (scripts/plb_mmgbsa.py)
seed = 20261010
n_boot = 10000            # at least 200
```

`labels` and `mmgbsa_file` are `name,value` lines (comma, tab or space; `#` comments; one header line allowed) and are input files: staged, and in the digest by content. Only ranks are used, so any monotone scale works. With no `labels` the baselines are computed and recorded and no comparison is made. Analogues without a label are listed under `unlabelled`; labels for names not in the run under `labels_not_in_run`.

Per baseline (`results.baseline.baselines.<crippen_logp|mmgbsa>`): `status` (`computed` or `skipped` with `reason`), `n`, `values`, `rho_baseline`, `rho_ddE`, `delta_rho`, `delta_rho_ci95`, `bootstrap`, `rho_baseline_vs_ddE`, `underpowered`, `verdict`, `verdict_key`. `results.baseline.detectable` is the smallest significant |rho| and the power at a true r = 0.7 for the labelled n (exact permutation null, as L4 and L8); `results.baseline.verdict` joins the per-baseline phrases. The phrases and what each licenses are in [tiers/index.md](tiers/index.md#baseline-control).
