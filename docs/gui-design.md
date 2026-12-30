# Smeltery as a standalone app: system design

The review in §7 is written as three lines of attack — data ownership, direct manipulation, operability — each argued against the standard that line of work has set. It is unsigned on purpose: what matters is whether an argument finds a defect and drives to a fix, not whose argument it is.

This document says what the system is and where its boundaries fall. It does not say who builds what or in which order; that is [gui-implementation.md](gui-implementation.md).

Every claim about the code was checked against this repository at `88cdbac`, and cites a file and line. Where a claim is a guess it says so. Line numbers drift, so a citation is a starting point rather than a promise.

---

## 0. The shape

Four rings. A ring may depend only on the ring inside it.

```
        adapters:  Bench panels, the CLI, the Tauri shell, providers, the job table
          ports:   StageStore, RunStore, ProviderRegistry, JobQueue, Identity
      use cases:   fork a pipeline, swap a block, re-run from cache, compare two runs
         domain:   structure, selection, pose, quantity, stage, run, cut, lineage
```

The centre has no interface vocabulary in it: no panel, no route, no TOML, no sqlite. Onion's failure mode is an anaemic centre, where the rules drift outward into whatever adapter needed them first. Section 5 shows that this has already happened twice, and names both.

---

## 1. Domain

**Structure.** Atoms with coordinates, plus named selections (below). A structure is one thing.

**Selection.** A named subset of a structure's atoms: `core`, `frozen`, `mutable`, `site`, `pocket`. A selection is part of the structure, not part of a connector. A mutation point is not a type: it is a structure carrying a `site` selection, which a generator consumes.

**Candidate.** A molecule under test, with its poses. **Pose.** One placement of one candidate.

**Quantity.** A number with four things attached, never a bare float: a name, a unit, whether it may be ranked on, and the rigour of the physics behind it. Rigour is comparable only within one quantity name (`methods/catalog.py:244`).

**Measurement.** A quantity produced for a structure, by a stage, under settings, with an uncertainty and a systematic floor or the honest absence of one.

**Stage.** A unit of work with declared ports (§2), declared settings, and a declared identity: the code, engines and inputs it reads. A stage is written for one structure. Mapping it over a set is the framework's job, not the stage's (§5.3).

**Cut.** A verdict over a ranked quantity, which may refuse to rank. The refusal is a result, not an error.

**Run.** What happened: the frozen inputs, the stages that ran, the measurements, the verdict, and the lineage back to what it was forked from.

**Lineage.** `{template: {id, config_sha256}, parent_run: {input_digest, record_sha256}}`. Content-addressed, no names and no timestamps (§7, Operability 3).

---

## 2. What joins a block to a block

This is the section the block library cannot be written without, and it comes before the palette.

The problem, in the owner's words: *"they can be a structure, they can be a set of structures, they can be a structure with a mutation point, they can be structures going into a block and energies coming out, they can be free energies coming out. There can be excitation spectra. There's a lot of possible connection points between blocks. And that's also why this has been really iffy."*

He is right that the list is open-ended, and the answer is not to enumerate it. A port is three independent choices plus the structure's own selections.

| part | values |
| --- | --- |
| cardinality | `one`, `set`, `family(parent)` |
| payload | `none`, `quantity(name, unit, rankable, rigour)`, `spectrum(axis, unit)` |
| selections | the named selections the port carries |

Every case in his list is a point in that space. "A structure with a mutation point" is `one` + `{site}`. "Structures in, energies out" is `set` in, `set` + `quantity(dE_int, kcal/mol)` out. "Excitation spectra" is `spectrum(wavelength, nm)`.

**Matching is by subset, with one split.** A block that needs geometry alone accepts a structure that also carries energies and ignores them. Exact type equality is what makes blocks feel welded together. But the rule is sound for data and unsound for constraints:

- **Carried data may be ignored.** A block ignoring an energy it does not need harms nobody.
- **Carried constraints may not.** A relaxer that does not understand `frozen` moves atoms the user pinned, and says nothing.

So the editor refuses a join where a selection marked as a constraint flows into a block that does not declare it honours that selection. The user may drop the constraint deliberately; the drop is recorded in the run's snapshot, so a run can always say it was run that way on purpose.

### 2.1 This is not hypothetical: the constraint already exists three times and is honoured nowhere in common

There is no selection vocabulary in the code today. There are three independent hand-rolled fixed-atom sets:

- `tiers.py:528-547`, `PairedPoses._relax_unmapped`: "MMFF94 minimization with every mapped atom fixed: only the substituent moves", via `ff.AddFixedPoint(a)` over the MCS mapping, then `out[mapped] = xyz[mapped]` so the copy holds bit for bit.
- `pocket_relax.py:6`: the same intent again, "with the common core held exactly where the parent pose put it", and its own wall term.
- `docking/united_atom.py:182`: a third `AddFixedPoint`, for its own reason.

And one place that relaxes with no fixed points at all: `ForceField._energies` (`tiers.py:1896-1903`) calls `ff.Minimize(maxIts=self.max_iters)` on the whole ligand. For strain measured against the free minimum that is the right thing; the point is that **nothing in the code says which of the two it is**, so no new block can tell whether it is required to honour the core or required to ignore it. The constraint lives in each tier's private method and in prose.

That is the mechanical reason the blocks "are not as modular as we'd like". It is not a missing feature. It is a missing vocabulary.

### 2.2 Where I would do it differently

A quantity carrying only a name and a unit is necessary and not sufficient. It would have caught the dye-trace defect fixed today in #179, where the trace assumed every run ranked on binding energy and spectra runs rank on distance from a target wavelength — kcal/mol against nm. It would not catch the live one: `gfn2` and `forcefield` both declare `quantity == "dE_int"`, the same name and the same unit as `field_interaction`, while `Gfn2.produces()` returns `{"E_gfn2"}` and its own summary says "never a ranker (xtb-vs-DFT Spearman 0.011)" (`tiers.py:1587`, `methods/builtin.py:369`). Hence `rankable` and `rigour` on the quantity, not just name and unit.

### 2.3 An engine pin sits on the block, not on the run

A block declares the engine version it was built against, and a run-level list of engine versions is derived from its blocks as a summary for the record and the export rather than as the source of truth.

The reason is the one the owner already settled: a block's identity is the engine, its version, the task and its parameters, and that identity is the cache key. A single pin for the whole run cannot describe a funnel in which MMFF, Vina, xTB and Ferric each move on their own schedule, and it would discard every cached block whenever any one engine moved — the same harm as the package-wide cache key in Operability 1.

The owner settled this himself on 24 December: per block. It is built per run today; moving it to the block is the change.

---

## 3. Use cases

Each is a named use case with inputs, result and failure. **[his]** marks a story taken from the owner's own words; **[inferred]** marks one I derived from the code or the persona, to be struck out or corrected rather than assumed.

| # | use case | inputs | result | fails when |
| --- | --- | --- | --- | --- |
| UC1 | **See what a run answered** [his] | a run id | what it is, what it was asked, what ran with its settings, the verdict | the record has no funnel: say so, show the rest |
| UC2 | **Fork a pipeline from a run** [his] | a run id | a new editable template, lineage recorded both ways | the run staged no config: refuse and say so, never rebuild silently (§7, Ownership 2) |
| UC3 | **Swap a block in a template** [his] | a template, a block, a position | a template that is valid, or a refusal naming the artefact or constraint that is missing | the swap drops a constraint: ask, and record the drop |
| UC4 | **Re-run from cache** [his] | an edited template | only what changed is computed | the cache cannot verify an engine build: compute, and say which stage was not reusable |
| UC5 | **Freeze and unfreeze** [his] | a template | a frozen snapshot, or an editable copy of one | a frozen template with a live run cannot be unfrozen in place: fork it |
| UC6 | **Mutate a running pipeline** [his] | a live run, an edit | the edit lands on a fork from the current state; the live run is untouched | the edit changes a stage already running: it applies from the next stage, and the run says so |
| UC7 | **Quick start** [his] | a downloaded app | a finished run on screen, with no toolchain | nothing installed can run a tier: say which tiers this install can run (§7, Operability 4) |
| UC8 | **Compare two runs** [inferred] | two run ids | the config diff, the shared stages, the quantities side by side | one config was reconstructed: refuse to call a reconstruction a difference |
| UC9 | **Read a run without Smeltery** [inferred] | a bundle | the record, inputs, poses and verdict, readable with no Smeltery | nothing: this is a file-format guarantee |
| UC10 | **Annotate a run** [inferred] | a run, a comment or proposal | stored and attributed | read-only refuses it (§7, Ownership 1) |

### 3.1 The panels, derived

| panel | use cases it invokes |
| --- | --- |
| Run summary | UC1 |
| Run compare | UC8 |
| Template editor + block palette | UC2, UC3, UC5, UC6 |
| Reuse view on the summary | UC4 |
| First-launch landing | UC7 |
| Bundle export / import | UC9 |
| Comments and proposals | UC10 |

**The audit, stated so it can be run:** a panel that invokes no use case is decoration; a use case no panel reaches is unreachable. Two failures today. UC4 has no panel: reuse is reported only as `results.reuse` and printed to stderr (`cli.py:487`), so a user cannot see whether the cache worked or ask for a recompute. UC6 has no panel at all and no mechanism: there is no way to edit a pipeline while its run is live, and `_busy_with` refuses the edit (`bench/api/pipelines.py:417`).

---

## 4. Ports

`StageStore` (a computation's identity and its stored result), `RunStore` (what happened), `ProviderRegistry` (the boundary to third-party code), `JobQueue` (liveness), `Identity` (who stamped a decision).

Two of these are already real ports: `providers/registry.py` loads providers from entry points, and `bench/adapters/run_store.py` walks the filesystem behind an interface. `StageStore` is a port in shape but its key reaches into the whole package (§7, Operability 1).

---

## 5. Where the code already is onion, and where it violates it

**It already is, in three places.** `src/smeltery/bench/use_cases/` is a real use-case ring, with `adapters/` beside it. `methods/catalog.py` is the domain as data, with no interface vocabulary in it. `providers/registry.py` is a port with adapters behind entry points.

**It violates it in four, and two are the anaemic centre arriving.**

1. **The data flow is hand-written in an adapter.** `gui/steps.py:47-71` declares `_INPUTS` and `_GIVES` as literal strings, with the comment "(static: the order of the steps is the data flow)". The domain already knows this — `needs` and `provides` over seven artefacts — and the adapter has its own copy that can disagree. This is the anaemic centre, already happening.
2. **Placement rules are duplicated.** `Pipeline.addable()` (`gui/pipeline.py:146`) filters on wired, implicit, placed and exclusive; `Pipeline.check()` enforces needs and provides one step later, plus two exceptions `addable()` cannot see (`pipeline.py:213-216`: `cut` needs `target_offset_nm` when `excited_states` is placed; `docking` drops its receptor need when its own params are set). Two rule sets, one of them blind.
3. **Execution order is declared twice.** `methods/__init__.py:262` `execution_order()` derives an order from each registration, and `planning.py:700-787` `build_plan` is a hand-written sequence of `_stage(...)` calls that never calls it. Nothing checks the two agree.
4. **A stage is written for many.** `Tier.run(candidates: list[Candidate], ctx: dict) -> None` (`tiers.py:61`), and nine tiers hand-roll the candidate × pose double loop (lines 324, 952, 1203, 1371, 1598, 1738, 1960, 2273) and mutate in place. The "one versus many problem" the owner named is this signature. A block written for one structure, mapped by the framework, with picking and ranking as explicit blocks, is the fix; it is also the largest single change in this document and the reason §6 of the implementation plan exists.

---

## 6. Who owns what

A component owns a fact when it is the only thing that can be wrong about it.

| fact | owner | holds? |
| --- | --- | --- |
| one computation's result | Ferric and the other engines | yes |
| what a stage is | the method catalog and tier registry | yes, since the quantity split: `gfn2` and `forcefield` measure `E_gfn2` and `E_mmff`, neither contradicts its tier, and a conformance test keeps a declaration from drifting from the thing it describes |
| what happened | the run record | yes: the lineage is in it, and so is whether its config was copied or rebuilt |
| a computation's identity | the cache | yes, since the key became (engine, build, task, parameters) rather than a hash of all 239 package files. `key_identity` is a projection of the `identity` the record writes, not a second reader, and a test pins that, so the key and the record cannot disagree about which build ran |
| liveness | the job table | yes: a supervisor that dies is reconciled to `failed` with the reason, and a silent run reads as `stalled`, derived on read so it cannot go stale |
| presentation | Bench, and nothing else | **no**: comments and proposals live in Bench's sqlite, outside the record and outside a bundle, so a run that is exported or moved loses the discussion about it and nothing in the record says there was any |
| delivery | the Tauri wrapper | **no**: it bakes the build machine's `.venv` path into the shipped binary (§7, Operability 5) |
| the third-party boundary | the provider registry | yes |

Six of eight hold. The pipeline name a run came from was listed here as invented in the browser; it is derived
there from the run's own campaign and digest so that reopening finds the same pipeline, which is presentation
deciding what to call something rather than inventing a fact, so it is not counted as a second owner.

Two remain, each with its fix in §7. Delivery is the packaging work's. Comments and proposals are a question of
what a bundle is for, which is open to him in §9.

---

## 7. Review findings

Thirteen findings, grouped by the line of attack that found them and ranked within each. Each is a finding about Smeltery, argued from the standard the reviewer at the head of that group has published; none is a quotation. Every one has a fix that keeps the scope. "Cut it", "defer it", "expert mode" and "document the limitation" were not accepted as answers.

### Local-first and data ownership

**Ownership 1. The Reader role is refused by the server it rests on.** `--read-only` refuses every unsafe method with no safelist (`bench/security.py:10-12,100`), and commenting, proposing, *and the editor's own step and impact POSTs* are all unsafe methods (`api/pipelines.py:598,632`; `api/runs.py:742,784`). I ran it: all four return 403. So a read-only Bench cannot draw the palette at all, and `ui/e2e/read_only_proposals.spec.ts` exists because this defect already shipped once.

Still open, and now the one place where this document asks for something the code argues against. The fix here is route intents, so that a reader can comment and the editor can still compute a preview. But `security.py` states the opposite as a decision, with a reason: "There is no safelist: a POST that only computes (an edit preview, a structure lookup) is refused too, so a public demo cannot write, and cannot be made to fetch or compute on a visitor's say-so." Loosening that is a judgement about what a public demo exposes, not a refactor, so it is open to him in §9 rather than taken here.
*Fix.* Declare an intent per route — `read`, `annotate`, `mutate`, defaulting to `mutate` so nothing silently opens — and have `read_only` refuse `mutate` only. Add `--no-annotate` for the public demo case the blanket rule was protecting. `WhoAmI` returns `{can_read, can_annotate, can_mutate}` and the frontend gate takes which one it needs.

**Ownership 2 (fixed). "A run directory is re-runnable on its own" was false for `[structure]`, and forking degraded silently.** A fetched structure is now staged under `inputs/<sha256>/` and read back from there, so a run whose structure was a PDB id re-runs from its own directory with no network; the source it presents is the one the first run recorded, because that source is inside the input digest. A fork of a run whose config was not kept is refused with a reason, and where a rebuild happens (the run page's "open the pipeline that made this", and the next round, neither of which has another run to offer) it is recorded as a rebuild, through to `/api/compare/config`. The finding as first written follows.

~~"A run directory is re-runnable on its own" is false for `[structure]`, and forking degrades silently.~~ `stage_inputs` stages only what is a file on disk now (`run_inputs.py:76`), and `structure.spec` may be a PDB id, so re-running re-fetches from RCSB, whose revision is deliberately outside the input digest (`providers/structure.py:68-73`). Worse, `next_round.from_run` falls back to `rebuild(load())` when no staged config exists (`next_round.py:105-108`), and `rebuild` restores only a minimal pipeline — the measurement basis, the remedy ladder, `[structure]`, `[docking]` and the pocket sites are all lost, as its own comment says.
*Fix.* Stage the resolved structure, not the spec: write the fetched text to `OUT/inputs/<sha256>/<spec>.pdb` and rewrite `structure.spec` to that path, with the original id in the manifest. The input digest is unchanged because it already hashes the text. Then make the lossy path impossible: `from_run` refuses with a reason instead of rebuilding, and any run Bench can open is launched with `--out` so it always stages a config. For runs that already exist, carry `lineage.reconstructed = [sections]` and refuse to call a reconstruction a difference.

**Ownership 3. A bundle ships the whole cache, including other campaigns'.** `run_bundle` does `out.rglob("*")` with no exclusions (`api/runs.py:631-637`), and `al.py:939` puts a stage store inside `OUT` when `--stage-cache` is absent. Under a widened cache, "download the bundle" hands over every computation in the workspace.
*Fix.* Give the bundle an explicit include-set from the contract — record, `config.toml`, `inputs/`, `poses/`, `structure/`, `steps/`, `attestation/`, `report*` — and move the active-learning default store out of `OUT` to the workspace store. A bundle then means one run, which is what UC9 promises.

### Direct manipulation and seeing the system

**Interface 1. The palette cannot show "why not" from the data it would be built on.** From a blank pipeline `addable()` offers all 18 wired methods including `cut`, `baseline` and `calibration`, every one of which needs an artefact nothing provides. An artefact gate computed from `needs`/`provides` alone gets it wrong in the other direction too, hiding `cut` forever in every absorption pipeline and hiding `docking` from anyone with a prepared receptor, because both exceptions live in `check()` where `addable()` cannot see them (`gui/pipeline.py:213-216`).
*Fix.* Replace `addable()` with one verdict function, `placement(key) -> Placement(level, reason)`, implemented by running the real check on a copy and mapping its first error: `ok | needs | conflicts | unwired | inert`. It inherits every exception, and anything added later, for free. `addable()` becomes a filter over it. The palette then renders all 23 blocks with a reason on each, which is what "plug and play" has to mean for someone who has not read the docs.

**Interface 2. Drag-and-drop would lie, because a position is discarded twice.** `StepEdit.op` has no `move` although `Pipeline.move()` exists (`api/pipelines.py:157`, `gui/pipeline.py:131`); `config_text.apply` appends a new table at the end of the file; and `Pipeline.from_config` re-derives order from the catalog, not from the TOML. I ran it: adding at position 0 comes back at position 2. And `build_plan` would ignore it anyway.
*Fix.* Make order a value rather than a line position. Add `order` as an optional param on every method, add `op: "move"` carrying `{key, after}`, and have `to_config`/`from_config` round-trip it. Then pin the two declarations together with a test that `build_plan`'s call sequence equals `execution_order()`, and invert the dependency so `build_plan` dispatches over `execution_order()` — the bodies do not move, the `if`-ladder becomes a loop. "After stage Y" becomes expressible, which today it is not.

**Interface 3. A user cannot see from a block's ports why two blocks will not join, and the error lands on a panel they were not looking at.** The Add buttons already exist (`StepPanel.tsx:162-180`), but their eligibility test uses `step.placed`, which is scoped to one step (`api/pipelines.py:650`). I ran it: on a docking pipeline the UI offers "Add Bound conformer", and after the click the error appears on the **Active site** panel, because `check()` attributes an exclusivity clash to whichever member comes first (`gui/pipeline.py:173-175`).
*Fix.* Test against the whole pipeline, not the step, and emit an exclusivity error on both members rather than the earlier one. Then show each block's ports on its card in the port vocabulary of §2 — what it takes, what it gives, which selections it honours — so a refusal reads as a sentence about the two blocks rather than a validation error.

**Interface 4. Grouping the palette by phase undoes the decomposition the catalog was written for.** Twelve of 23 methods land in `score`, and `hierarchy()` — whose own docstring calls itself "the ladder a GUI draws as its palette" — groups by rung, not phase. Meanwhile the editor's drop targets are `step`, a third axis that cross-cuts both: `baseline` is phase `score` and lives in the Cut step.
*Fix.* Group by `step`, the axis that answers "where does this go", with rung as a badge inside each group and phase as the sort key within a step. Compute each step's artefacts from the union of its methods' `needs`/`provides` and delete the hand-written `_INPUTS`/`_GIVES`, so the palette, the drawing and the checker read one source.

**Interface 5. A drag-only palette would pass the accessibility check.** `a11y.spec.ts:5-14` loads each route and scans it with no interaction at all, filters to serious and critical, and visits exactly one of the six step panels. Keyboard operability is not machine-detectable, so axe returns it as manual and the filter discards it. `ParamRow` sets `aria-invalid` but its error text has no id and no `aria-describedby`, so a screen reader hears "invalid" and not why.
*Fix.* Write the keyboard contract into the palette's acceptance criteria rather than retrofitting: one tab stop, arrow navigation, Enter adds at the computed position, focus moves to the new block and a polite live region announces it, `Ctrl+Arrow` as the keyboard equivalent of a drag. Extend the a11y spec to take states, not just paths, add a keyboard spec that builds a pipeline with `page.keyboard` alone, and fix `ParamRow`'s `aria-describedby` now.

### Operability

**Operability 1. The cache is destroyed by this document's own releases.** Both the stage key and the per-SCF key embed `identity()`, whose `smeltery_source_sha256` hashes every `.py` in the package — I counted 239 files, `bench/` and `gui/` among them (`reuse.py:123-132,512`; `scf_reuse.py:136`). Every UI change in this plan empties every user's cache, with no migration.
*Fix.* Use the mechanism already built for exactly this and used only by `measure_item`: `code_trace`, whose docstring states the property — "An edit anywhere else in the package (a CLI flag, a GUI view, a new module) leaves the manifest unchanged". Key on the traced manifest instead of the package digest, reusing the existing `get_traced`/`traced_path` storage shape. Fix the thread bug this exposes first: `code_trace._on_start` appends to a shared `_active` list (`code_trace.py:46`), and Temporal activities run concurrently via `asyncio.to_thread`, so two open traces cross-contaminate. Then ship `smeltery cache adopt` so existing stores survive.

**Operability 2. The widened cache is dead on the Temporal backend, and Bench already launches on it.** `temporal_run.py:1147` constructs `RunStages(inp.out)` with no store, which sets `enabled = False`; `run_cli` has no stage-cache parameter at all; and `launch_run.py:184-190` appends `--stage-cache` and `--temporal` in the same argv, so the flag is accepted and ignored while `_command`'s docstring promises reuse.
*Fix.* Thread the store through `RunInput` into the activity — `StageStore` holds only a resolved path and pickles cleanly across the existing checkpoints — and make the silent case loud: a `--stage-cache` the backend cannot honour exits with the reason rather than running without it.

**Operability 3. A declaration is only as good as what stands behind it, and two declarations already have nothing behind them.** This is the attack on §2's constraint rule: a block that claims to honour `frozen` and does not is the failure the refused join cannot catch. There are two live instances of exactly that shape. `funnel.paired_delta` refuses a non-free-energy tier with `getattr(tier, "is_delta_g", True) is False` — defaulting to **True**, and the attribute is absent on `Gfn2`, `ForceField`, `FieldInteraction` and `FieldDftInteraction`; only `Docking` declares it (`funnel.py:71-76`, `docking/tier.py:37`). And `_tier_floor` instantiates the tier with no knobs (`gui/pipeline.py:275-290`), so a floor measured at PBE/STO-3G is checked against a pipeline whose basis the palette just changed. `_validate_cut` bounds `keep` and `min_pairs` and never looks at `floor`: I ran it, and `floor = -5.0` passes, which makes the cut unable to refuse.
*Fix.* Three things, in this order. Make a missing declaration a refusal rather than a permission: `getattr(tier, "is_delta_g", False) is not True`, with the attribute required by the protocol. Add a catalog-against-tier consistency test asserting `catalog()[k].quantity in tier.produces()` for every wired method — the `gfn2` mislabel reached this plan because nothing checks it. Give `Param` the bounds it needs (`min`, `max`, `exclusive_min`, `unit`), enforce them in `Param.check`, which both the GUI and the CLI go through, and make `systematic_floor` settings-aware so changing a basis visibly invalidates the floor. For the selection rule itself, the same shape applies: a block declares which selections it honours, and a conformance test moves a pinned atom and asserts it did not move. A declaration that no test stands behind is a comment.

**Operability 4. The app looks for a Python that exists only on the build machine, then falls back to the one name that is broken on both new targets.** `main.rs:217-232` resolves `.venv` from `CARGO_MANIFEST_DIR`, a compile-time path from the builder's checkout, so every distributed build falls through to `python3` — which on Windows is a Store alias that succeeds into a stub, so the app hangs for the full 90-second timeout and then reports "did not answer /healthz", the wrong diagnosis. Nothing in CI builds the app at all: no workflow mentions Tauri or cargo.
*Fix.* Resolve the interpreter at runtime from the resource directory, bundle `python-build-standalone` plus a pre-resolved site-packages tree built in the release job, keep `CARGO_MANIFEST_DIR` out of the shipped binary behind a `debug_assertions` gate, and probe each candidate for an importable `smeltery` on a supported version so a Store stub is rejected by name. Then add the workflow that builds and launches the bundle on all three platforms, because the `deb` and `appimage` targets have never been verified by anything but a person on one machine.

**Operability 5. The funnel the app advertises cannot be installed on two of the three targets, and one tier's environment plumbing is Linux-only.** Vina publishes Linux wheels only — no macOS wheel and no Windows wheel at any version I could see on PyPI. `_xtb_env()` sets `LD_LIBRARY_PATH` with a hardcoded `lib/x86_64-linux-gnu` (`tiers.py:1420-1436`), which is meaningless on both. `pdb2pqr` is in no extra at all, while four CI jobs install it out of band and the demo ships a pipeline that needs it, so the seeded workspace raises `ToolMissing` on a clean install. And ferric publishes no macOS x86_64 wheel, so an Intel Mac must build Rust and libint2 — the toolchain the app exists to remove.
*Fix.* Make the external tools a declared, platform-aware part of the app: a `sys.platform` switch for the library path, the xtb binary carried per target in bundle resources, `pdb2pqr` declared in the `bench` extra so CI and a user's install stop diverging. For Vina, the thing that makes the other targets possible is a wheel that does not exist, so either build it with `cibuildwheel` or drive the upstream standalone executable through the existing provider entry point, which is the shape xtb already uses. Then have `GET /api/capabilities` probe each tier and have the palette and the summary say which tiers this install can run — the catalog already renders `wired=False` with a reason, so an `available=False` reuses a contract the UI draws today.

**Operability 6. The cache would serve failures and timeouts forever, with no way to ask for a recompute.** `checkpoint.put(row)` runs before the `converged` check (`tiers.py:916-925`), `ScfReuse` applies no filter on put or get, timeouts are deliberately outside the key (`cli.py:121`), and there is no `--no-reuse`, no `--refresh`, no eviction and no `smeltery cache` command — while Bench always passes `--stage-cache`, so a GUI user cannot opt out at all.
*Fix.* Store an outcome class and refuse to serve a non-terminal entry; put every timeout bound into the key, so a longer budget is a different key rather than a hit on a refusal; add `--refresh[=STAGE]` and a per-stage Recompute control on the summary, which is also UC4's missing panel; and add `smeltery cache status|prune|drop`, surfaced as one line in the app, so the store is visible and bounded in something people install. Also: `StageStore.put` publishes with `os.link` and swallows the failure to stderr (`reuse.py:375,555-559`), so on a filesystem without hardlinks — now reachable, since the app lets the user choose where the workspace lives — the cache silently never works. Detect it once and fall back to exclusive-create plus `os.replace`, and surface the reason on the summary, where `why_not` already exists and is printed only to the console.

**Operability 7. Editing is not non-destructive on the Temporal path.** The finished-record guard is inside `if command is None and not temporal` (`launch_run.py:135-136`), and the Temporal guard returns as soon as the live marker is cleared, which happens when a run finishes. The next line then calls `write_staged` unconditionally, rewriting `config.toml` under a finished record — after which attestation reports the run as having no observable config, and the compare view would show the new config beside the old numbers.
*Fix.* Move the finished-record check into the guard for every backend, and have `write_staged` refuse to overwrite a `config.toml` whose bytes a sibling record's `results.config.sha256` names. This is the invariant UC5 and UC6 rest on, so it gets a test on both backends.

---

## 8. Corrections to the earlier plan

Three claims in `2026-12-24-plan.md` were wrong and are withdrawn.

- **Generation is not invisible to Bench.** `GET /runs/{id}/attrition` returns the generator's rejections and `Attrition.tsx` renders them, with a test. The real gap is narrow: `[generation]` is not a `MethodSpec`, so the palette can never place it. Registering it is the fix, and it belongs in the palette work rather than outside the plan.
- **TDDFT does not recompute.** `excited_run` already measures per molecule through `measure_item` with a traced code manifest and caches optimized geometries. It is the template for the per-computation cache, not an example of the gap.
- **The catalog has 23 methods, not 24**, and four wired ones are registered outside `builtin.py` — `bound_pose`, `given_poses`, `charge_sensitivity`, `baseline`. Three of them carry the defects in Interface 3 and the inert-block finding.

## 9. Open questions, for the owner to settle

1. Does a bundle carry comments and proposals, or only the numbers, poses, config and decisions? Ownership 3 narrows what a bundle holds; it does not answer this.
2. Do MMFF and GFN2-xTB become rankers? Operability 3 closes the hole that lets them rank by accident. Making them real rankers needs a paired two-leg measurement and a floor measured on ΔΔ, which is a measurement campaign, not wiring.
3. Where does the workspace live on macOS and Windows? Today it is XDG everywhere.
4. Is the ELN boundary "Smeltery owns the run, not the lab"?
5. Should `--read-only` keep refusing every unsafe method, or gain route intents so a reader can comment and the editor can still compute a preview? `security.py` argues for the first, in so many words: no safelist, so a public demo cannot be made to fetch or compute on a visitor's say-so. The second is what makes the Reader role work at all, and what the comment and proposal system was built for. This is a judgement about what a public demo exposes, which is why it is here rather than done.
6. Should a stage's position become a value a config can set, so the funnel can be reordered in the editor? The declared needs-and-provides graph already refuses an order that consumes what nothing has produced (the cut first is refused), but it is silent about cost, and it allows two orders that are wrong in practice: PoseBusters after the SCFs, which measures expensively and then discards the pose, and MMFF strain before PoseBusters, which yields a strain number for a pose about to be rejected, because the strain tier only refuses a pose when a PoseBusters report already exists. So the order would need a third kind of declaration before the editor could stop either. More to the point, making the order editable reshapes the funnel's flow, which is his to settle.
