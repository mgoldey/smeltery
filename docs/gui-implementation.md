# Smeltery as a standalone app: implementation plan

Companion to [gui-design.md](gui-design.md), which says what the system is. This says who owns which piece, what each piece's interface is, and what proves it works. Nothing here is a schedule.

A component here is a unit with one owner, one interface and its own tests. The rule the components are drawn by: **a component owns a fact when it is the only thing that can be wrong about it.** Where two components can be wrong about the same fact, that is a defect, and §10 lists the four that exist today.

---

## The components

| # | component | owns | ring |
| --- | --- | --- | --- |
| C1 | Port vocabulary | what a block takes and gives | domain |
| C2 | Selections | which atoms a constraint covers | domain |
| C3 | Quantity | a number's name, unit, rankability and rigour | domain |
| C4 | Catalog conformance | that a declaration matches the thing declared | domain |
| C5 | Placement | whether a block may go here, and why not | use case |
| C6 | Order | the sequence stages run in | domain + use case |
| C7 | Computation identity | a computation's key and its stored result | port |
| C8 | Lineage | what a run was forked from | domain |
| C9 | Snapshot integrity | that a frozen config stays frozen | use case |
| C10 | Capability | what this install can run, and who may change what | port |
| C11 | Palette and editor | the panels for C1-C6 | adapter |
| C12 | Delivery | getting it onto a machine | adapter |

Each section below gives the interface, the change, the tests, and what it may not touch.

---

## C1. Port vocabulary

**Interface.** On `MethodSpec`: `ports: tuple[Port, ...]`, where a `Port` is `(direction, cardinality, payload, selections)` with `cardinality in {one, set, family}`, `payload in {none, quantity(name, unit), spectrum(axis, unit)}`, and `selections` a frozenset of selection names. A `join(out: Port, in_: Port) -> Join` returns `ok`, `needs(...)` or `drops_constraint(name)`.

**Change.** Derive the first `ports` from today's `needs`/`provides` mechanically, so no method's behaviour changes on the first commit, then widen where the seven artefacts are too coarse. `needs`/`provides` stay as the compatibility shim until C5 and C11 both read `ports`.

**Tests.** A table test over all 23 methods asserting the derived ports reproduce today's `check()` verdicts exactly, so the vocabulary is proved to be a refactor before anything rests on it. Property test: subset matching is reflexive and transitive on payloads and never on constraints.

**May not touch.** The run record. Ports are a design-time fact, not a result.

---

## C2. Selections

**Interface.** On a structure: `selections: Mapping[str, frozenset[int]]`, names from a closed set (`core`, `frozen`, `mutable`, `site`, `pocket`). On a stage: `honours: frozenset[str]`. A stage that receives a selection it does not honour is a refused join unless the config carries an explicit `drops = ["frozen"]`, which is written into the run snapshot.

**Change.** Three hand-rolled fixed-atom sets become one declared selection: `PairedPoses._relax_unmapped` (`tiers.py:528`), `pocket_relax`'s held core, and `docking/united_atom.py:182`. `ForceField` declares that it changes no geometry at all, which is the correction this entry needed: it minimizes a PRIVATE COPY of the pose for the strain number (`tiers.ForceField._check_atom_order`, "a private copy: `pose.coords_ang` is only read"), so the pose the later stages measure is untouched. Describing it as relaxing everything reads as a hazard to a paired core, and it is not one.

**Tests.** The conformance test that makes the declaration worth something: for every stage declaring `honours={"frozen"}`, run it on a structure with a pinned atom and assert the coordinate is unchanged bit for bit. A stage that claims the selection and moves the atom fails. Plus a test that a dropped constraint appears in the snapshot.

**May not touch.** Any number. This component changes what is declared and what is refused, never what is computed.

---

## C3. Quantity

**Interface.** `Quantity(name, unit, rankable: bool, rigour)`. `MethodSpec.measures` (the physical quantity, for the rigour ladder) and `MethodSpec.ranks_on` (what a downstream cut may consume), replacing today's single `quantity`.

**Change.** `gfn2.measures = "dE_int", ranks_on = None`; the same for `forcefield`; `field_interaction.measures = ranks_on = "dE_int"`. `rank_evidence` carries the correlation out of the prose summary and onto the block's card, so "cannot be ranked on, Spearman 0.011 against DFT" is data.

**Tests.** `catalog()[k].measures in tier.produces()` for every wired method. A cut configured against a `ranks_on = None` stage is an error naming which stage would have to be added.

---

## C4. Catalog conformance

**Interface.** One test module, no runtime surface.

**Change.** Assert, for every wired method: the declared quantity is produced; the declared ports reproduce `check()`; `is_delta_g` is present (and `funnel.paired_delta` refuses its absence rather than assuming True); `inert_with` names a real branch in `build_plan`; `execution_order()` equals `build_plan`'s call sequence.

**Why it is its own component.** Every defect in `design.md` §7 that reached a written plan reached it because a declaration and the thing declared disagreed and nothing compared them. This is the component that stops that class.

---

## C5. Placement

**Interface.** `Pipeline.placement(key, at=None) -> Placement(level, reason)` with `level in {ok, needs, conflicts, unwired, inert}`. `addable()` becomes `[k for k in catalog() if placement(k).level == "ok"]`.

**Change.** Implement by running the real `check()` on a copy and mapping its first error, so the cut/excited and docking/params exceptions are inherited rather than reimplemented. Add `inert_with` to `MethodSpec` for the blocks that place cleanly and do nothing (`paired_poses` beside `given_poses`), raised as a warning so the pipeline still runs. Emit an exclusivity error on both members, not the earlier one. Build `placed` from the whole pipeline, not one step.

**Tests.** From a blank pipeline, every method's verdict is asserted by name, so the "18 offered, all invalid" state cannot come back. An absorption pipeline offers `cut`. A pipeline with a prepared receptor offers `docking`. `given_poses` beside `paired_poses` reports inert on both panels.

---

## C6. Order

**Interface.** `order` as an optional int param on every method; `StepEdit.op = "move"` carrying `{key, after}`; `build_plan` dispatching over `execution_order()`.

**Change.** Invert the dependency so the hand-written sequence becomes a loop over the declared order; the stage bodies do not move. `to_config`/`from_config` round-trip the value, so position is a value and `config_text.apply` needs no reordering and comments survive.

**Tests.** C4's order-conformance test comes first and must pass before anything else here lands. Then: a move round-trips through TOML; an order that puts a stage before a provider of something it needs is refused by `check()`.

---

## C7. Computation identity

**Interface.** `StageStore.key(stage, reads, settings, engines) -> str`, where `reads` are the artefacts the stage declares it reads and `engines` the engines it declares it drives.

**Change.** Key on `code_trace`'s manifest instead of the 239-file package digest. Key on declared reads rather than "input files", so the vacuum leg keeps its cross-pocket hit and a docking stage is correctly invalidated by its receptor. Put every timeout bound in the key. Store an outcome class and refuse to serve a non-terminal entry. Extend `refusal()` to every declared engine, keyed on the binary's sha256 rather than its version string, so conda's xtb and apt's xtb are different keys. Thread the store through `RunInput` so Temporal reuses too, and exit with a reason where it cannot. Fix `code_trace._on_start`'s shared `_active` list before any of it, because Temporal activities trace concurrently. Detect hardlink support once and fall back to exclusive-create plus replace. Ship `smeltery cache adopt|status|prune|drop` and `--refresh[=STAGE]`.

**Tests.** The cross-pocket vacuum leg still hits after a pocket change. A GUI-only edit does not invalidate an entry (the test that would have caught Operability 1). A non-converged SCF is stored and not served. A longer timeout is a different key. Two concurrent traces in one process do not contaminate each other. The same computation from the CLI and from Bench produces one key.

**May not touch.** The run record's shape. The cache is keyed by identity; what happened is C8's.

---

## C8. Lineage

**Interface.** `results.lineage = {template: {id, config_sha256}, parent_run: {input_digest, record_sha256}}`, written where `results.config` is written — after the analyses, never before.

**Change.** Pipelines get a stable `pipeline_id` carried by rename and regenerated by clone (done: `.lineage.json` in the pipeline folder, which also records the run a pipeline was built from), because the run record must not point at a renameable directory name: today's "a run record stores no pipeline name, so no run is orphaned by a rename" is a stated invariant, and lineage must keep it. `forked_at` was to go to `ext.smeltery.lineage` in the core record and not into `results`, because a wall-clock time in `results` poisons every analysis key. That reason stopped holding when `lineage` was excluded from `reuse.visible_digest` outright, which was done so that forking a run does not invalidate its parent's analyses: the exclusion covers the time with everything else, `tests/test_lineage.py` pins that two otherwise identical runs still hash alike, and the time therefore rides on `results.lineage.parent_run`, which the core record then carries with the rest of the block rather than by a second path. The parent run is added to the core record's `data[]` as an input, which is what it is. `lineage` is added to `CONTRACT_KEYS`, the gui-contract table and `_timeless`'s exclusion tuple in the same commit.

**Tests.** An analysis key is unchanged by forking. A renamed pipeline still resolves from a run. A deleted pipeline resolves to "this run's frozen config", with the recreate path offered. Every pre-lineage run still opens.

---

## C9. Snapshot integrity

**Interface.** No new surface; a guard and a refusal.

**Change.** ~~Move the finished-record check out of `if not temporal` into the guard for every backend. Have `write_staged` refuse to overwrite a `config.toml` whose bytes a sibling record names.~~ Both done, and both were real: a durable launch into a directory holding a finished record was allowed, and `write_staged` is reached by `smeltery run --out` without passing the launch guard at all. ~~Stage the resolved structure rather than a PDB id.~~ Done: a structure fetched from the network is kept under `inputs/<sha256>/` like any other input and read back from there, so a run whose structure was a PDB id re-runs from its own directory with no network. The source it presents is the one the first run recorded, not the path of the copy, because `inputs.structure.source` is inside the input digest and a re-run has to hash to the same inputs as the run it reproduces. ~~Make `from_run` refuse rather than silently rebuilding a minimal pipeline, and label any older reconstruction so the compare view will not call it a difference.~~ Both done. The refusal says what a rebuild would and would not recover, `rebuild_from_record` asks for one explicitly, and the home screen offers it on the refusal itself; the mark travels from the pipeline's parent through `--rebuilt-from-record` into `results.lineage.parent_run`, and `/api/compare/config` reports it, because a rebuilt config is an ordinary file whose text cannot say it was rebuilt. No screen reads that route yet, so that half of the label is on the contract and not yet on a page. **C9 is complete.**

**Tests.** On both backends: a launch into a directory holding a finished record is refused. A run whose structure was a PDB id re-runs from its own directory with no network. A fork from a config-less run refuses with a reason.

---

## C10. Capability

**Interface.** `GET /api/capabilities` gains a per-tier `available` with a reason; `WhoAmI` returns `{can_read, can_annotate, can_mutate}`; each route declares `intent in {read, annotate, mutate}`, defaulting to `mutate`.

**Change.** `--read-only` refuses `mutate` only, so a reader can comment and the editor can still compute a preview; `--no-annotate` covers the public demo. ~~The tier probe calls the existing `xtb_path`, `pdb2pqr_exe` and a `vina` spec check~~ — the probe is done, and three bespoke checks turned out to be unnecessary: a block declares its engines now, and `engines.installed` answers for any of them through the same reader the run record uses, so the probe is one function over the declarations. The palette renders it with a reason, and the block stays listed and addable. Still to do: the permission half, which is the route intents and the two flags.

**Tests.** A read-only server returns 200 for the editor's preview POSTs, 403 for a launch, and 200 for a comment; with `--no-annotate`, 403 for the comment. A probe on a machine without xtb reports the xTB tier unavailable with the reason, and the summary says so.

---

## C11. Palette and editor

**Interface.** Panels only. Everything it shows comes from C1-C6; it holds no rule of its own.

**Change.** Blocks grouped by step, with rung as a badge and phase as the sort within a step. Every block rendered with its verdict from C5 and its ports from C1, including the ones that cannot be placed. `_INPUTS`/`_GIVES` deleted and computed from the union of each step's methods' ports. Keyboard contract: one tab stop, arrows to move, Enter to add, focus to the new block, a polite live region, `Ctrl+Arrow` as the drag equivalent. `ParamRow` gains `aria-describedby` and bounds from C3's `Param`.

**Tests.** Flow-level Playwright, each spec from a fresh workspace: `quick_start`, `compose`, `snapshot`, `run_lineage`, `reader`, `keyboard`. Three harness changes have to land first, or four of the six cannot be written: a per-spec workspace route, a second app mounted read-only on its own port so `reader` does not skip, and a fixture run that actually records a config so `snapshot` has something to open and `run_lineage` something to diff. Make the six a named project so `--project=flows` is a short local gate, since post-merge discovery is the real defect.

**May not touch.** Any rule. If the palette needs to know something the catalog cannot tell it, that is a C1-C4 change, not a panel change.

---

## C12. Delivery

**Interface.** The bundle, and what it carries.

**Change.** Resolve the interpreter at runtime from the resource directory; bundle a standalone Python plus a pre-resolved site-packages tree; keep the build machine's path out of the shipped binary; probe candidates for an importable `smeltery` so a Store stub is rejected by name rather than becoming a 90-second hang. Scrub the server-shaping environment from the child, and make readiness mean the UI loads, not that `/healthz` answered. Give Windows a graceful stop and both platforms a process-tree kill, so closing the window does not leave xtb running. Declare `pdb2pqr` in the `bench` extra and drop the four out-of-band CI installs. Platform-switch the xtb environment and carry the binary per target. Seed the demo when the root is empty and serve the landing path from the API, so the first launch opens a finished run with no change to the Rust shell. Decide the workspace location per platform.

**Tests.** A workflow that builds and launches the bundle on all three platforms, asserts `/healthz`, asserts `GET /` is the app and not a 401, asserts the landing redirect, and asserts no child process survives the window closing. A `quickstart` cell in the wheel smoke test that installs, runs `--demo`, and opens the pipeline that needs `pdb2pqr` — the assertion that would have caught the demo shipping a broken preview. A second Playwright project on WebKit, which is the engine two of the three windows actually use.

---

## Where the components touch, and who yields

| both want | owner | the other does |
| --- | --- | --- |
| whether a block may be placed | C5 | C11 renders the verdict |
| the order stages run in | C6 | C7 keys on what a stage reads, never on position |
| what a stage reads | C1 | C7 consumes the declaration |
| what a run says happened | C8 | C7 may not write to the record |
| what this install can do | C10 | C11 and C12 read it |

Only one component writes any given fact. Where a reviewer found two writers, it is in the section below.

---

## The four places two components can be wrong about one fact today

1. The data flow: `methods` declares `needs`/`provides`, `gui/steps.py` hand-writes `_INPUTS`/`_GIVES`. → C11 deletes the second.
2. Placement: `addable()` and `check()`, with `addable()` blind to two exceptions. → C5 collapses them.
3. Execution order: `execution_order()` and `build_plan`. → C6 makes the second read the first, C4 pins them.
4. A run's pipeline: the record stores no name by design, and the browser invents one. → C8 gives it an id.

---

## What the record does not carry, found by drawing the screens

Drawing the run view turned up sixteen places where a screen has to state something the record does not hold,
or read it from a route that does not serve it. They are listed here rather than in the components above because
each one is a small, separable piece of work that someone can pick up, and because a screen cannot be more honest
than the record behind it: every one of these is a sentence a reader would otherwise have to take on trust.

Owned by **C7 (computation identity)**:

1. ~~`GET /api/runs/{id}/reuse`, serving the record's `results.reuse` block unchanged, its `scf` sub-block
   included.~~ Done, and read: the route serves the block as the record holds it, answering `present: false` with a
   reason for a run made without a store, and the Trace tab's provenance panel now says per stage whether it was
   computed here, served and from which run, not cacheable and why, or absent from the block. The time table names
   the served rows. Being offered no store, finding nothing in one, and the record naming no entry are three facts
   and the screen says which.
2. ~~Write `results.reuse` on the Temporal path.~~ Done: `RunInput` carries the store, the plan activity opens it,
   and the record carries the block. The store survives the stage checkpoints, which is what lets the measurement
   see it. Per-SCF reuse is still not wired on that path: its legs run in their own activities, so a second
   identical run is served the measurement but still schedules its score activities. That remainder stays here.
3. ~~Stop passing `--stage-cache` together with `--temporal`, or honour it there.~~ Done, by honouring it: Bench
   passes the workspace store on both paths again, and a durable run reuses from it.
4. ~~Record whether a stage entry was published.~~ Done: each cacheable stage carries `published`, one of
   `written`, `already_present` or `failed: <reason>`, so "stored for later" is a fact the record holds.
5. ~~A per-key bypass for `--stage-cache`.~~ Done: `--recompute STAGE`, repeatable and carried onto the durable
   path, runs that stage rather than serving it and declines its SCF legs too, since serving the legs would
   recompute nothing. The stored entry is kept, because the run meant to check it must not replace it. Two things
   the entry said nothing about now sit on it: `recomputed`, so a stage run on purpose is not read as a miss, and
   `output_digest_timeless`, which is what a comparison must be made on -- the calc log carries each SCF's
   `seconds`, so two identical measurements never share a plain `output_digest`.
6. ~~`POST /api/runs/{id}/stages/{stage}/recompute`.~~ Done: it stages this run's own `config.toml` into
   `<name>-recheck-<stage>` beside it and submits the run there with `--recompute <stage>`, so the record being
   checked is left where it is -- a recheck that wrote over it would have verified nothing, which is why `resume`
   refuses a finished directory too. The answer names the field to compare on, `output_digest_timeless`, because
   timings move between two identical measurements and the plain digest would report a difference every time. It
   refuses, having written and submitted nothing, where there is nothing to check: no record, no staged config, a
   run made without a store, a stage the record does not mention (naming the ones it does), a stage the record
   marks not cacheable (with the record's own reason), or a recheck already started. The served stage's panel in
   the Trace tab carries the button, which says what it costs rather than reading as a refresh.

Owned by **C8 (lineage)**:

7. ~~`ext.smeltery.forked_from`, the parent run's input digest and directory, written when a pipeline built with
   `POST /api/pipelines {from_run}` is launched.~~ Done, by content rather than by directory: the pipeline records
   the run it was built from with the time it was forked, the launch passes both, the record carries them in
   `results.lineage.parent_run`, and the core record carries the whole block at `ext.smeltery.lineage` with the
   parent in `data[]` as the input it is.
8. ~~A pipeline name, or the stable `pipeline_id` C8 proposes, in the run record.~~ Done, as the id and not the
   name: `results.lineage.template.id`, with the config's hash as the launch read it. A run launched by hand
   records no block at all, which is a different fact from one whose pipeline could not be named.
9. ~~A config diff between two runs.~~ Done: `GET /api/compare/config` answers both halves of the question, the
   settings as dotted keys with each run's value and the text diff with its comments, and allows both arms to be
   the same run, which `/compare` refuses. A config that will not parse reports an unknown diff rather than an
   empty one.

Owned by **C11 (palette and editor)**:

10. ~~Engine, version and task on the catalog itself.~~ `gui/blocks.py` carried a declared table from method key to
    engine, distribution and task to get the editor built. The entry said it should be deleted once the catalog
    carries them; checking that against the code says the catalog cannot carry them for most blocks as it stands,
    and deleting the table would make the editor less accurate rather than more.

    `Method.engines` and `Method.task` read `_tier_facts`, which reads the tier class. Eleven of the nineteen blocks
    the table names have no tier at all (`structure`, `pocket`, `bound_pose`, `parity`, `pocket_relax`,
    `field_clash`, `posebusters`, `calibration`, `charge_sensitivity`, `baseline`, `cut`): they are hooks and
    gates, so there is nothing for the catalog to read an engine from, and all eleven report `engines = ()` today.
    The twelfth is `docking`, whose tier declares `engines` as a method on the instance because which engine runs
    follows from the provider it was built with, so the class states nothing and the catalog reports `()` there
    too. The table meanwhile says "AutoDock Vina", which is the default provider's engine stated as if it were
    fixed. So the table is not a duplicate of the catalog: it is a second, partly wrong answer.

    Done, and the fix was one field wider than this entry said. `MethodSpec` gains `declares_engines`,
    `declares_task`, `engine_note` and `asks_for`; `Method.engines` and `Method.task` fall back to the first two,
    with the tier's own declaration winning wherever there is one, because that is what the stage cache keys on.
    Every block answers now, where eleven answered nothing. A block that can name no engine says why instead: the
    cut, parity and the field-clash gate are smeltery's own arithmetic, PoseBusters is a package the engine
    registry does not key, and docking and rescoring follow the provider a run was built with. No cache key moved,
    because `CACHEABLE_TIERS` is `field_interaction` and `field_dft_interaction` alone and both already declare
    `ferric` on the tier itself.

    The fourth field is the correction. This entry said the table's third column was a duplicate of the catalog,
    which it is not: that column says what the block asks its engine to do ("a GFN2 single point in the field and
    in vacuum"), and the nearest thing the catalog had was `summary`, which says what a block is for or what it
    refuses ("a gate on ionization state, never a ranker"). Those are different sentences, so deleting the column
    would have lost one. `asks_for` is its home, `task` stays the vocabulary key for the same thing, and the
    editor's table is gone.

    Two things left, neither a screen fix. PoseBusters is a real dependency with a version the editor could show,
    so registering it as an engine would let a pose-validity result be keyed; that is a decision about the cache.
    And the field-clash gate and PoseBusters have no task in the vocabulary: both are geometric checks, and the
    nearest key, `descriptors`, says "read from the molecular graph alone", which a distance against a pocket
    charge is not. Rather than file them under a key that is wrong, they declare none.

Not owned by a component above, and each a few lines:

11. ~~Carry `"seconds"` in `planning.funnel_counts`'s per-stage comprehension.~~ Done: every funnel row carries
    the time its stage took, so `GET /api/runs/{id}/stages` reports a real number for each. A run recorded before
    this carries them only in `results.stages`, so a screen still reads both and says which it read.
12. ~~Time the `parity` gate and the `cut` stage.~~ Half of this was wrong when it was written: parity has passed
    through `_stage` since the library code moved out of the CLI, and `plan.stage_seconds["parity"]` held its time
    all along. What was missing was the funnel row, which `funnel_counts` synthesises and gave no time to. The cut
    half was right, and the cut is now timed by its own `_stage` call. Kept and corrected rather than deleted,
    because a reader working through this list reads a removed entry as an oversight.
13. ~~Make `candidate` optional on `GET /api/runs/{id}/lineage`.~~ Done: with no candidate it serves the run's own
    half, the provenance and the stage log's seconds, without making the caller name a molecule. It is no longer
    the only route carrying per-stage seconds, but it remains the only one for runs recorded before entry 11.
14. ~~Record the kind of an explicit `[cut] floor`.~~ Done, as far as it can be done without guessing. `[cut]
    floor_applies_to` states which kind the explicit floor bounds, validated against `smeltery.floor`'s two kinds,
    and `inputs.floor` carries it only when stated, so a config from before this knob keeps its input digest. The
    run's own report says what the kind means for this cut: a difference floor is the kind the paired cut
    compares, and an absolute one bounds a single value and is conservative here by roughly sqrt(n). Declaring an
    absolute floor is allowed rather than refused, because a deliberately conservative floor is a legitimate
    choice; what is not legitimate is an absolute number passing as though it were the right kind, which
    `smeltery.floor` records as having happened on a real result in this project.

    What is left is the tier side, and it is a question rather than an omission. `Tier.systematic_floor` returns a
    bare float, so a tier's own floor has no kind either. No cut is affected today: `field_interaction` and
    `field_dft_interaction` both return None, so every cut runs on an explicit number, and the one measured floor
    in the tree (`XTB_VS_DFT_MAE_KCAL`, an xtb-vs-DFT mean absolute error, which is absolute by the module's
    definition) belongs to a quantity the catalog types as a gate and not a ranker. Giving `systematic_floor` a
    kind means deciding what each measured floor actually bounds, which is a measurement question and not a
    refactor.
15. ~~`GET /api/tasks/{id}/calcs`, the live checkpoint's own lines.~~ Done: the tail of `OUT/calcs.partial.jsonl`,
    oldest first and bounded, with the fields a progress panel needs -- candidate, pose, leg, rung, seconds,
    whether it converged, and whether the line was served from the store, which reads the line's own `reused_from`
    rather than guessing. A line that will not parse is skipped and counted in `torn`, since a write cut short by a
    kill is a torn line rather than a crash, and showing fewer lines silently would hide it. `present` is false
    with a reason for each of the three ways there is nothing to read: the task is not a run, it has written no
    line yet, or it finished and deleted the checkpoint, its lines now being in its record. The work panel reads
    the last line and says which candidate and pose the run is on, which the SCF bar above it cannot answer: a
    candidate with six poses and one with two are not half the run each. An expected finish is still not offered,
    because a mean SCF time over a mixed ladder would be a guess dressed as an estimate.
16. ~~A read state for comments.~~ Done: `comment_reads` records how far a reader has read one run's comments,
    `CommentOut` says `read` of itself, and `POST /api/runs/{id}/comments/read` moves the mark, with a button on
    the thread that says how many are unread. The run tab's badge counted every comment as waiting, so it said five
    were waiting when five had been read and answered; it counts the unread ones now.

    Two choices in it, both deliberate. The mark is a comment id rather than a time: `created_at` has one-second
    resolution, so two comments written in the same second share one and a mark stored as a time would read both
    when the reader had seen one. `for_run` therefore orders by `created_at, rowid` -- a total order rather than a
    sorted one -- because the mark asks which comment came before which.

    And it is keyed by reader as well as by run, though this entry assumed one reader and a Bench serves one
    person. The identity is already there, being the one a comment's author comes from, so keying on it cost
    nothing and leaves a second reader on the same store nothing to migrate. With one reader it behaves exactly as
    a per-run mark would.

A seventeenth was listed here and is wrong: that `catalog()['gfn2'].quantity` reads `dE_int` where GFN2 produces a
total energy. It did, and the measure-and-rank split had already fixed it before this list was written. On main the
catalog says `measures = "E_gfn2"`, `ranks_on = None` and `is_delta_g = False`, which is what the tier's own code
says. The line is kept, struck, rather than quietly deleted, because the list is the sort of thing a reader works
through and a removed entry reads as an oversight.

---

## What is already done

The run summary screen is merged: it is C11's first panel, and it rested on nothing else here, which is why it
could be built first. C3 and C4 are merged. C7 is merged in part -- a block's identity is its engine, version, task
and parameters, that identity is the cache key, the key no longer hashes every file in the package, and a binary
engine is keyed by the sha256 of its file -- with the Temporal path, the outcome class and the cache commands still
to do.

Two screens have been drawn and reviewed: the pipeline editor, built and open as pull request 189, and the run
view, whose wireframe produced the sixteen asks above. Both were reviewed before they were built, and the run view
failed twice on the same fault: it stated provenance the record does not carry. That is the fault the list above
exists to fix.
