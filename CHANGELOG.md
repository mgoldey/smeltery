# Changelog

All notable changes to smeltery are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versions are derived from git tags
(hatch-vcs), and the project does not yet follow a stable-API promise. Entries are grouped from the merged
pull requests; numbers refer to issues or pull requests on the smeltery tracker.

## [Unreleased]

- **The dye docs say what a first run costs and needs.** The `azo-dyes` example counted eight geometry optimizations;
  it does 35, because its 27 reference dyes are computed too, and its run time is now given as an estimate (14 to 26
  hours) and called one. The pages say that a dye run started from a terminal keeps finished molecules only with
  `--stage-cache`. The campaign guide recommended unoptimized geometries, which the calibration found 111 nm off with no
  ranking; it now starts from the calibrated settings. The README names the dye pipeline.
- **The pinned stack moves to mcp 2.4.1** (was 2.3.0) in both environments. The stack's attestation moves from the
  0.5.1 release commit to 8c2cddf, the main commit that carries the matching pin; PyPI's attestation 0.5.1 still pins
  mcp 2.3.0. smeltery's own requirement is unchanged (`mcp>=2.3`).
- **The record says what became of each write to the stage store.** `StageStore.put` returns False when an entry of
  that key is already there, and a failed hard link went to stderr and nowhere else, so a run whose store silently
  took nothing looked exactly like one whose store took everything. Each cacheable stage in `results.reuse` now
  carries `published`: `written`, `already_present`, or `failed: <reason>`. A stage nothing can store carries none,
  rather than claiming a write that never happened.
- **A benchmark, a ladder or a reaction path can be read in Bench.** These runs answer a question about a method
  rather than ranking candidates, so every column of the Runs table is empty for them, and they were left out of
  the listing with a comment saying why. Leaving them out was right; leaving them nowhere was not, since a run
  that computes for minutes and then cannot be read in the app is the gap the run screen exists to close. They
  now have their own table under Runs and a page showing what the run answered, what it computed and reused, and
  the files it wrote. The table on that page is rendered by the workflow that wrote the run, so the app and
  `smeltery run` cannot disagree about what it answered, and a record this build cannot lay out still serves its
  answer and says what it could not render. Two things found on the way: a workflow run was classified by a
  funnel parse *failing* rather than by its own marker, so the day `load_run` learns to read one every benchmark
  would have appeared as a screen with no candidates; and the benchmark table's summary rows were misaligned,
  because a column wide enough for the entry names was not wide enough for "mean |error|".
- **The gate order is the user's, in the config and in the editor.** `planning._run_gates` ran PoseBusters, then the
  force field, then xtb, in a sequence written into that function, and the editor's own note said so: drawn the other
  way round, it told the user the run would undo the arrangement. `[gates] order` now carries it, the editor has Run
  earlier and Run later on each gate, and it draws the order that will run. The order names only some gates if you
  like; the rest keep their registered places after them. This is not a preference: a pose one gate rejects is not
  measured by whatever runs after it, so with the force field first a bad pose is reported by the force field instead
  of by PoseBusters, which is the gate that names the unrelaxed junction and the knob that fixes it, and poses
  PoseBusters would reject are strained and recorded first. The editor warns about exactly that arrangement, and a
  reordered run gets its own `input_digest`, while a config that only writes the shipped order down keeps the digest
  it had. Stages other than the gates cannot be reordered, because each one's place is fixed by the artefacts it
  needs, and a move of one is refused with that reason.
- **A read-only Bench takes a comment and a proposal, and still nothing else.** `--read-only` refused every unsafe
  method, so a shared demo could be read and not discussed: the comment box and the proposal form were hidden on
  exactly the server they are for, and a reader could read a discussion without joining it. Three writes are now
  allowed and listed in one place (`security.READ_ONLY_WRITES`): a comment, marking comments read, and a proposal.
  Each only records what a reader said about a run, none touches the task queue, the pipeline store, the record or
  the stage store, and the read state is keyed by reader, so one reader marking a run read leaves another's unread
  count alone. Everything else stays refused, a POST that only computes (an edit preview, a structure lookup, an
  impact estimate) included, so a demo still cannot be made to fetch or compute on a visitor's say-so. The test
  walks the OpenAPI schema and holds every write route that is not one of the three to the 403, so a write added
  later is refused until somebody puts it on that list on purpose.
- **A benchmark, a ladder or a reaction path can be started and run from Bench.** The landing page offered eight
  examples; `smeltery new --from <name>` has always resolved a name against the prebuilts *and* the workflow
  examples, so the three that ask a question about a method could be copied by somebody who knew a name and by
  nobody who did not. They are now offered beside the rest, under a heading of their own, and the tier's words are
  said once rather than over each of its cards. Starting one used to lead nowhere: Run checked every config as a
  screen, so a benchmark was refused with four errors about a pocket, a field and a cut it does not have, although
  the runner behind the button (`smeltery run`) has always dispatched on the config. Run now checks a workflow
  config with the workflow's own validator and launches it; under a durable queue, where `smeltery run` refuses a
  whole-run workflow, it says that instead of launching and dying on a flag nobody chose. An example that ships no
  finished run reports no verdict rather than INCOMPLETE, which read as a broken ranking.
- **The cache key and the run record cannot disagree about which build ran, and a test says so.** They were listed
  as one fact with two owners. They are not: `engines.key_identity` is a projection of the `identity` the record
  writes, not a second reader of the same registry. The test pins both halves of that -- every field the key
  selects exists in the record's identity and carries the same value, and the key never carries where a build sits,
  since two machines with the same engine must agree or nothing is reused across them. Without it, renaming a field
  in `identity` would silently leave the key carrying None for it and no longer telling two builds apart.
- **A run whose structure was a PDB id can be re-run from its own directory with no network.** The fetched
  structure is now kept under `inputs/<sha256>/` like any other input and read back from there. Staging could not
  do it before, because at staging time a PDB id names nothing on disk; the bytes arrive later, when the structure
  stage fetches them, and the only thing kept was the cleaned receptor, which is a different file -- re-running
  from it would skip the chain selection and cleaning that produced it. The copy is offered only when its own
  bytes still hash to what the manifest recorded, and the source it presents is the one the first run recorded,
  not the path of the copy, since `inputs.structure.source` is inside the input digest and a re-run must hash to
  the same inputs as the run it reproduces.
- **A fork refuses rather than quietly rebuilding the config it could not copy.** Forking a run whose config was
  not kept beside it used to hand back a pipeline rebuilt from the record, which looks like a copy and is not: it
  drops the comments, and in this project a config carries its documentation in them. A fork exists to change one
  thing and compare, so a reconstruction that silently changes many is the wrong default. The refusal says what a
  rebuild would recover and what it would not, and `rebuild_from_record` asks for one deliberately. A rebuild is
  then recorded as one, from the pipeline's parent through `--rebuilt-from-record` into
  `results.lineage.parent_run`, and `/api/compare/config` says which side was rebuilt: the rebuilt file is an
  ordinary config with ordinary settings, so without the mark a diff against the parent reads every dropped comment
  as an edit somebody made. The home screen offers the rebuild on the refusal itself, since saying a
  rebuild is possible with nowhere to ask for one would be worse than not saying it.
- **A durable run reuses the stage store and records what it reused.** `--stage-cache` reached the argv and nothing
  else: the workflow's plan activity built its stage bookkeeping with no store, so the flag was accepted, did
  nothing, and left no `results.reuse` in the record to say so -- a run that reused nothing and a run that reused
  everything were indistinguishable afterwards. `RunInput` now carries the store, its plan activity opens it, and
  the record written at the end carries the block, so an identical second run is served the measurement from the
  first one's entry. Per-SCF reuse is not wired on that path yet; its legs run in their own activities. The store
  survives the stage checkpoints, which is what lets the measurement see it, and a payload from an execution
  started before the field decodes with it unset, as that run behaved.
- **The palette says which blocks this machine could not run.** A block whose declared engine is absent now carries
  the reason, naming the engine and what is missing, and stays listed and addable: a pipeline is a document, and
  whether it runs here is a different question from whether it is worth writing. `engines.installed` answers it
  through the same reader the run record uses, which replaced the three bespoke checks the plan called for, now
  that every block declares its engines. It is kept apart from `engines.refusal` on purpose: that one turns down a
  build it cannot NAME, including a dirty one that runs perfectly well, and greying such a block would be wrong.
- **A block says what it does to the geometry it is handed.** An analogue's pose is paired to its parent's by
  copying the common core exactly, so pose noise cancels in a difference, and whether a later block keeps that core
  fixed decides whether the cancellation survives it. Three blocks treated it three ways and nothing said so:
  `paired_poses` relaxes the substituent with every mapped atom fixed, `pocket_relax` relaxes each pose in place
  holding the core and returns it bit for bit, and `forcefield` minimizes a private copy for the strain number and
  moves nothing at all. `MethodSpec.geometry` declares it against a four-word vocabulary, checked like the task so
  a typo cannot become a fourth stance, and the palette shows it beside what a block takes and gives. A block whose
  code does not say plainly declares nothing and is shown as "not stated", which is not the same as changing
  nothing: a guess there would read as a promise that a paired core is safe.
- **The report's control sweep no longer depends on the order it clicks in.** The browser test that checks nothing
  on the report edits the method or starts work clicks every button on the page, from a list taken before the first
  click. Clicking one can remove it -- a submitted comment form, or a mark-read button with nothing left to mark --
  which renumbers every button after it, and an index-bound locator then waits for an element that will never
  attach. The loop holds each button's own node instead, so a node that has gone fails at once and cannot be
  renumbered underneath the loop; a click that fails for any other reason now names the button it was on.
- **The mark-read button shows once a page, not once a thread.** The mark covers a whole run, but the button sat on
  every comment thread, and the report page renders one per candidate and one per pose: the same count, repeated,
  each press doing the same run-wide thing. It is on the run's own thread now, where the discussion is.
- **Every block declares its engine, its task and what it asks that engine to do.** The pipeline editor carried a
  table of its own from method key to engine name, which was a second answer and wrong in two places: it named
  AutoDock Vina for `docking`, whose engine follows from the provider a run was built with, and smeltery for every
  block whose tier declares nothing. Eleven of the nineteen blocks it named have no tier at all, so the catalog
  reported no engine for any of them. `MethodSpec` gains `declares_engines`, `declares_task`, `engine_note` and
  `asks_for`; `Method.engines` and `Method.task` fall back to the first two, the tier's own declaration still
  winning wherever there is one, because that is what the stage cache keys on. A block that can name no engine says
  why: the cut, parity and the field-clash gate are smeltery's own arithmetic, PoseBusters is a package the engine
  registry does not key, and docking and rescoring follow the provider. The editor reads the engine's build through
  `smeltery.engines.identity`, the ladder the run record uses, so a binary on PATH now shows the version the record
  would carry. No cache key moved: `CACHEABLE_TIERS` is the two ferric tiers and both declare `ferric` on the tier.
- **A finished run record cannot be overwritten, on either backend.** A record is named for its config's input
  digest and the write that ends a run replaces whatever sits at that path, so launching into a directory that
  already holds one destroys it. The in-process path refused that; the durable path did not, and a durable run
  would have overwritten a finished record at the end of however long it took. Both refuse it now, before anything
  is written. `write_staged` is the same hole one level down, reached by `smeltery run --out` without passing the
  launch guard at all: it now refuses to replace a `config.toml` whose bytes a finished record beside it names,
  because the record's own account of what it ran would stop being true and nothing afterwards could tell. Writing
  the same bytes again is not a change, so relaunching an unchanged config still works.
- **A live run says which candidate it is measuring.** `GET /api/tasks/{id}/calcs` serves the tail of the run's own
  checkpoint, so per-candidate progress is read off the run rather than worked out from `done`, `total` and
  `reused`, which cannot answer it: a candidate with six poses and one with two are not half the run each. Each
  line says its candidate, pose, leg, rung, seconds and whether it converged, and whether it was served from the
  store, which reads the line's own `reused_from`. A torn line -- a write cut short by a kill -- is skipped and
  counted rather than shown as a crash or silently dropped, and `present` is false with a reason for each way there
  is nothing to read: not a run, no line written yet, or finished and its checkpoint deleted. The work panel reads
  the last line under its SCF bar, and says nothing there when there is nothing to say.
- **A comment can be read.** `CommentOut` carried no read state, so "unread" could not honestly be shown to anyone,
  and the run tab's badge counted every comment as waiting: five waiting when five had been read and answered.
  `comment_reads` records how far a reader has read one run's comments, each comment says `read` of itself,
  `POST /api/runs/{id}/comments/read` moves the mark, and the thread carries a button saying how many are unread.
  The mark is a comment id rather than a time, because `created_at` has one-second resolution and a time would read
  two comments written in the same second when the reader had seen one; `for_run` now orders by `created_at, rowid`
  so that "before" is defined rather than left to the store. It is keyed by reader as well as run: a Bench serves
  one person, but the identity is already there and keying on it leaves a second reader nothing to migrate.
- **A block can pin its own engine build.** `require_engine` in a method's own section
  (`[field_interaction] require_engine = "0.1.0rc15"`, or a table where a stage drives more than one engine) pins
  that stage's build, where `[run] require_engines` pins every stage that drives the engine. A funnel's engines move
  on their own schedules, so a fork that changes one stage's engine no longer has to declare a build for the whole
  run. A block's pin wins over the run's for the engine it names; naming an engine the block does not drive is
  refused; and two blocks that pin one engine to two builds are refused before any work, since one machine runs one
  build. Like the run's, it never moves `input_digest`: it is not a knob, and it is taken out of the section before
  the tier is built and before a hook-bearing method's section goes into the inputs.

- **A served stage can be checked from the app.** `POST /api/runs/{id}/stages/{stage}/recompute` stages the run's
  own config into a new directory beside it and runs that stage rather than serving it, so the stored entry the
  fresh number is compared against is left where it is: a recheck that wrote over it would have verified nothing,
  which is why `resume` refuses a finished directory too. The answer names the field to compare on,
  `output_digest_timeless`, since timings move between two identical measurements of one geometry. It refuses with
  a reason, having written and submitted nothing, where there is nothing to check: no record, no staged config, a
  run made without a store, a stage the record does not mention, one it marks not cacheable, or a recheck already
  started. The stage panel in the Trace tab carries the button, worded as the run it starts rather than a refresh.
- **A cached stage can be run again and compared against its stored entry.** `--stage-cache` had no bypass, so
  there was no way to verify a cached number: the only lever was deleting the store. `--recompute STAGE`
  (repeatable, and carried onto the durable path) runs that stage rather than serving it, and declines its SCF legs
  too, because serving the legs would recompute nothing and compare a cached number against itself. The stored
  entry is left where it is, since the run meant to check it must not replace it: `put` keeps the first complete
  entry under any one traced manifest, so the fresh measurement either finds its own manifest already stored or
  lands beside the first under a manifest of its own. Every entry in `results.reuse` now says whether it was `recomputed`, so
  a stage run on purpose and one the store simply did not hold are different facts, and the stage panel says which.
  Each entry also carries `output_digest_timeless`, which is what a comparison has to be made on: the calc log
  carries each SCF's `seconds`, so two identical measurements of the same geometry never share a plain
  `output_digest` and a check against that would report a difference every time.
- **A cut's floor can say which kind of error it bounds.** `inputs.floor` held a value and a source, so nothing
  said whether the number bounds one value or a difference -- the distinction `smeltery.floor` exists to make
  structural, and which it records as having been got wrong on a real result here. `[cut] floor_applies_to` states
  it, `inputs.floor` carries it only when stated so older configs keep their input digests, and the run's report
  says what it means for this cut: a difference floor is the kind the paired cut compares, an absolute one bounds a
  single value and is conservative here by roughly sqrt(n). An absolute floor is allowed and labelled rather than
  refused, because a deliberately conservative floor is a choice someone may want to make on purpose.
- **A reaction's transition state can be found with one config, with and without a catalyst.** `[reaction]` takes a
  reactant and a product and does what is done by hand: a relaxed scan of the bonds that change for the guess
  (`smeltery.workflows.scan`, which is new; ferric has the saddle search and the walk down, and nothing to start them
  from), the climb to the transition state, and the walk down both sides, which must end at the reactant and product
  given, isomer included, or the run fails and says what it found. `[catalyst]` runs the same reaction with the
  catalyst there and compares. The example, `smeltery new --from proton-relay`, has a water molecule lower the barrier
  of formamide's proton transfer from 46.2 to 19.5 kcal/mol at B3LYP/6-31G(d,p), the two published values, in 3 minutes
  on 4 cores. `smeltery mcp` gains `find_reaction_path`. The engine vocabulary gains two tasks, `transition_state` and
  `reaction_path`.
- **Geometries can be optimized through a ladder of methods with one config.** `[refine]` embeds a molecule's
  conformers, or takes yours from an XYZ file, optimizes them at the cheapest level, and hands each dearer level only
  what stands within a window of the lowest, starting from the geometry the last one left. Duplicates are merged, a
  geometry that failed or whose bonds changed is dropped by name, and the record keeps every survivor's height at every
  level, so a window that nearly dropped a winner says so. `smeltery new --from conformer-ladder` takes 40 geometries
  of 2-aminoethanol to 7 at PBE-D3(BJ)/def2-SVP in under 3 minutes on 4 cores; `smeltery mcp` gains `refine_geometry`.
- **The benchmark example's data is credited and its licence stated.** Its geometries and reference values are the ACONF
  subset of GMTKN55, which its authors publish under CC BY 4.0. docs/licensing.md had called the terms unknown. The
  file now carries the copyright line, the licence and what was changed, as that licence asks, and was compared with the
  authors' own copy: every geometry and value is the same.
- **A method can be benchmarked with one config.** Running a method over a reference set and working out its errors was
  a script everybody wrote. `[benchmark]` is the first of the workflows (`smeltery.workflows`, docs/workflows.md):
  configs `smeltery run` takes that ask something other than which analogue wins, so they have no parent, pocket or
  cut. It runs each level of theory over a reference set, reports every entry's error and the averages, names what
  failed, and calls one level better than another only when the set can tell. Every calculation goes through the stage
  store like a screen's. The example, `smeltery new --from alkane-benchmark`, shows PBE 0.59 kcal/mol off on 15 alkane
  conformer energies and PBE-D3(BJ) 0.07, in 99 s on 4 cores. `smeltery mcp` gains `benchmark_method`, and `run_result`,
  which reads a finished workflow's answer. Density functionals run on `defgrid3` here: ferric 0.1.0rc15's default grid
  puts butane's two conformers in the wrong order. Bench leaves these runs out of its list instead of showing a
  finished run as a dead screen; it has no page for them yet.
- **The API serves what a run reused.** `results.reuse` was written and no route served it, so the one question the
  stage ladder exists to answer -- computed here, or served from the store -- could not be asked of the API at all.
  `GET /api/runs/{id}/reuse` serves the block unchanged, its per-stage provenance and its `scf` sub-block included.
  A run made without a store answers `present: false` with a reason rather than a block of zeros, because being
  offered no store and reusing nothing are different facts (docs/gui-implementation.md, C7).
- **A pipeline has an identity that outlives its name, and remembers the run it came from.** A pipeline was its
  folder's name and nothing else, so a run could only point at it by naming a folder the user may rename, and
  `from_run` was a request parameter written down nowhere: no run pointed at its parent and no parent at its
  children, which is what makes a fork untraceable. Each pipeline folder now carries a `.lineage.json` holding a
  stable `pipeline_id` and, for one built from a finished run, that run's `input_digest` and `record_sha256`. A
  rename moves the folder and the identity with it; a clone gets an id of its own and keeps the parent, because the
  config did come from that run; a pipeline made before this adopts an id the first time it is read. Both appear on
  `GET /api/pipelines/{name}`. The run record does not carry them yet (docs/gui-implementation.md, C8).
- **The API says what differs between two runs' configs.** `GET /api/compare` compares results, so "they ranked
  differently" was a claim it could make and "one setting differs" was not, which is the question a fork raises:
  a run forked from another is interesting exactly because something was changed. `GET /api/compare/config?a=&b=`
  answers both halves, the settings as dotted keys with the value each run used and the text diff with its comments
  and unchanged lines, since a config in this project carries its documentation in its comments. A list of tables is
  indexed, so a pocket site added at the end reads as one added site rather than as every later site changing. A
  side that does not set a key reads `"<unset>"`, a config that will not parse reports an unknown diff rather than
  an empty one, and a run whose config was not kept beside it is never reported as matching anything. Both arms may
  be the same run, which `/compare` refuses (docs/gui-implementation.md, C8).
- **A run records where it came from.** A run recorded its campaign and nothing about its origin, so a pipeline
  forked from a run produced runs that pointed at neither the pipeline nor the parent, and no screen could trace a
  fork or compare two runs' configs. `results.lineage` now carries `template` (the pipeline's stable id and the
  hash of the config as that launch read it) and `parent_run` (the forked run's input digest and record stamp).
  Bench passes both when it launches a pipeline; `smeltery run --from-pipeline ID[:SHA256] --from-run
  DIGEST[:SHA256]` is the same thing by hand, and a run started without them records no block rather than an empty
  one, because coming from no pipeline and having an unnameable one are different facts. The block is excluded
  from `reuse.visible_digest`, so forking a run does not invalidate its parent's analyses, and it carries no time
  for the same reason: a wall clock in `results` would give two identical runs two keys.
- **The stage ladder says whether a stage was computed or served.** The route existed and nothing read it, so the
  panel under every stage still told the reader that this app could not say, and the time table's served row read
  "not recorded: no route serves this run's reuse block". Both read `GET /api/runs/{id}/reuse` now. A stage answers
  computed here, with whether it was stored for a later run; served, with the run and directory it came from; not
  cacheable, with the record's own reason; or absent from the block, which is said rather than drawn as computed. A
  candidate answers with the SCF legs served against those computed, and says the count is the run's rather than
  that candidate's, because the record keys legs by their own identity and a leg's identity names no candidate. A
  run offered no store says so, which is a different fact from a run that was offered one and found nothing.
- **The core record says where a run came from, and counts its parent as an input.** `results.lineage` has no slot
  in the core schema, so it goes to `ext.smeltery.lineage` whole, as the stage reuse block does, and the parent run
  is added to `data[]` with role `input`: a reader walking that list for what a run consumed now finds the parent
  without having to know that lineage exists. The block also carries `forked_at`, the moment the pipeline was built
  from its parent, observed by the workspace at that moment rather than by the launch, since a pipeline may be
  forked today and run next week. A run launched by hand carries no block and adds no input, because absent and
  empty are different facts.
- **One rule about where a block may go.** `Pipeline.addable` listed the conditions itself -- wired, not implicit,
  not placed, not ruled out by something placed -- and the editor's per-place verdict (`gui.blocks.fit`) listed the
  same four again with its own sentences. Both now read `gui.blocks.why_not_placeable`, so the blocks the palette
  offers and the sentence it says about one cannot drift apart. Three tests hold it: the palette offers exactly what
  nothing rules out, an offered block is never refused for a reason that is not about the place, and a placed block
  is refused at every place with the same words.

### Fixed
- Results no longer tells a reader of a one-measurement run that there is no SEM when a spread was recorded.
  `funnel.resolved` tests whether each SEM is finite, not how many measurements are behind it, so a candidate
  measured once can still carry the unpaired spread and resolve on it -- the azo-dyes run does, with `n = 1` and a
  SEM of 37.19. The page said the uncertainty was the cut's floor, which for such a run describes a verdict that was
  not reached that way. It now says which of the two is true, deciding on whether a positive finite SEM was recorded
  rather than on `n`, and `funnel.resolved`'s docstring says what the code tests.

- Text files are read and written as UTF-8 everywhere, rather than in whatever codec the platform happens to
  use. On Windows the active code page is not UTF-8, so a plain `pip install` garbled every accented character
  in an example config or a decisions file.
- SDF and MOL2 paths are opened by Python instead of by RDKit (`smeltery.sdf_io`). RDKit opens a path in C++
  with the platform's narrow-character codec, so on Windows a run computed everything and then failed to save
  its poses when the folder it wrote into had an accent in its name.
- **Every stage of the funnel records the seconds it took.** `planning.funnel_counts` built each per-stage row from
  four keys and dropped the time, so `GET /api/runs/{id}/stages` reported `seconds: null` for every row but the
  measurement although the run had timed them all, and the cut never passed through `_stage`, so no figure for it
  was recorded anywhere. Each row now carries `seconds`: the stage log's own figure for a logged stage, the plan's
  tally for electron parity (which writes no stage-log entry), and the cut's own, now that it is timed like
  everything else. `None` still means the stage was not timed rather than that it took no time: a measurement served
  from the stage store ran nothing, and a `generate` row's molecules came from an earlier run this one only reads a
  file from (docs/gui-implementation.md, 11 and 12).
- `GET /api/runs/{id}/lineage` no longer requires a candidate. The steps it serves, and their seconds, are the
  run's: the stage log belongs to the run and not to any one molecule, so a screen that wanted the ladder's timings
  had to name a candidate it had no other use for. With `candidate` absent the answer is the same join without the
  four fields that belong to a candidate -- its mean, its standard error, how many poses stood behind them and the
  poses themselves -- and `candidate` is null, which is what tells the two bodies apart. Naming a candidate is
  answered exactly as before (docs/gui-implementation.md, 13).


- **danuglipron-halogen plans as written, and now resolves.** Its analogues' substituents are embedded in vacuum
  on the parent's pose, so four of them sat inside the 7LCJ pocket and G10 refused the run. The example carried a
  named skip for it, because the remedy, `[pocket_relax]`, is hashed into the plan and so means re-measuring a real
  campaign rather than replanning one. That run is done (2026-12-25, ferric 0.1.0rc15, 33.1 CPU-h over Temporal):
  every pose is now 1.25 A or further from a pocket charge, and three analogues move, exactly the three whose
  substituents were inside the pocket (bnz-C34-Cl by 11.03, bnz-C34-CH3 by 3.54, bzim-C9-CH3 by 2.12 kcal/mol),
  while the other nine shift by 0.31 or less. The cut goes from one group of twelve to four, so `keep = 3` keeps
  bnz-C34-Cl, bnz-C34-F and bzim-C9-Cl. No shipped example is exempt from planning as written now.

### Added
- XYZ files too, and the external DiffSBDD runner's SDF. `bound_pose` read a parent pose with `MolFromXYZFile`,
  which opens the path in C++ like the rest, so a bound-pose run could not read a parent from a folder with an
  accent in its name; it now goes through `sdf_io.read_xyz`. `generate/_sbdd_runner.py` runs under DiffSBDD's own
  Python and imports nothing from smeltery, so it carries the same approach inline rather than importing it.
- **A block's identity is `(engine, engine version, task, parameters)`, and that identity is the cache key.** Every
  tier now declares the `engines` it drives (`smeltery.engines.ENGINES`) and the `task` it asks them for
  (`smeltery.engines.TASKS`: a single point, a geometry optimization and a frequency are different blocks of one
  engine, not one block with a hidden switch), and both go into the stage, analysis and per-SCF keys. A binary engine
  is keyed by the **sha256 of its file**, not the version string it prints -- `xtb 6.7.1` from conda, from apt and
  from source are three programs under one string -- so a stage computed under one xtb is no longer served under
  another. `refusal()` now asks of every declared engine the question it asked of ferric alone, so a declared engine
  that is absent, unreadable, or installed by a channel that rebuilds one version refuses reuse for the stages that
  declare it and only those. The run record carries `blocks` (stage, task, engines) and `engines` (each build),
  outside `input_digest`: which build answered is a fact about the run, not a change to the question.
- `smeltery cache status | adopt | prune | drop`: the stage store was invisible from the command line -- no way to
  ask how large it is, what is in it, or to throw an entry away. `status` also prints this install's engine builds.
- `[run] require_engines = { xtb = "6.7.1" }` and `smeltery run --require-engine NAME=VERSION|NAME=sha256:HEX`: read
  the installed engine and refuse the run, before any work, when it is not the build the pipeline declares. A version
  pin cannot refuse a rebuild of that version, which is what `sha256:` is for; a build whose `--version` names no
  version is refused as unreadable rather than passed, and an absent engine is told apart from one that answers
  nothing. In `[run]`, so it never moves `input_digest`.
- **Bench draws an excited-state run's spectra.** The Results page of a run with an `[excited_states]` step opens
  on them, with the ranking underneath: each molecule's recorded excitations as sticks under the band they broaden into,
  beside the parent's, with the target, the band the cut ranked (moved by the `[calibration]` shift when there is one)
  and the cut's floor either side of it. The stretch past the highest computed root is shaded as not computed. The line width is the reader's choice and changes
  nothing the run ranked. `GET /api/runs/{run_id}/spectra` and `/spectrum` serve it; `smeltery.gui.results.spectra`
  reads the roots and refuses a file that does not match the run record. Every other run's pages are unchanged.
- **A run opens on what it is and what it answered.** `/run/{id}` landed on Results, which is the ddE table and its
  figures: an answer to a question the reader had not been told. The new first tab, `summary`, states the campaign,
  the run directory and the digest; what the run was asked (parent, candidate count, the quantity it ranks on and the
  stage that produced it, the cut's keep and z, the floor and its source); the verdict in the app's one wording for
  it, UNRANKED included; every stage of `results.funnel` in execution order with the candidates it took and passed on,
  its seconds, and the settings it ran under; and the top of the cut, with a link to the full result. Nothing new is
  recorded: `results.funnel` said which stages ran, `tiers[]` held the settings each one ran under, and
  `inputs.<section>` the rest, and no view ever joined the three. A tier reports the settings it ACTUALLY ran under,
  which can be more specific than the config asked for (a preset resolves to a basis and a functional). A stage that
  records no settings of its own says so rather than showing an empty cell, since "nothing recorded" and "no settings"
  are different facts to a reader deciding whether to trust a number; `GET /api/runs/{id}/stages` serves the join and
  `settings_from` always names where the values came from. Not to be confused with `results.stages`, the stage-reuse
  bookkeeping.
- **G10, the field-clash gate, on by default.** `smeltery run` now measures, before any SCF, the closest approach of
  every pose atom to the pocket charges and refuses (or, with `[field_clash] on_clash = "drop"`, drops the pose index
  from every candidate) any pose under `min_distance_ang` (default 1.0 A, the library's "inside a charge" line). A point-charge field has no repulsion, so a
  pose inside the protein converged cleanly to a spurious dE_int and nothing flagged it: a paired cdk8 run whose parent
  was never placed in the pocket (centroid at the coordinate origin, 14 A away) returned +47 and -211 kcal/mol, with all
  six analogues agreeing to 0.8 kcal/mol on the -211 pose. The gate always records its distances in
  `results["gates"]["field_clash"]`, even when `enabled = false`. **This changes existing runs:** a config whose poses
  clash now stops at the plan stage; the MCP screen builder sets `on_clash = "drop"` so a screen drops and reports
  instead of refusing, and its docked-pose counts can fall accordingly.
- `[pocket_relax]`: tier 1 of a relax ladder for paired analogues. MMFF94 plus a wall against every pocket charge
  site, core held exactly, so a substituent relaxed in vacuum does not land inside the protein (lig_28 and lig_30
  cleared G10 at the crystal pose with it). Opt-in. `xtb = true` adds tier 2: GFN2-xTB in the field plus the same
  wall, continuing from the tier-1 geometry (`tiers.xtb_energy_gradient` reads xtb's gradient, which includes the
  field's force). The wall is soft against a full charge, so tier 2 can end closer to a site than tier 1; G10 judges.
- **Smeltery as an app** for Windows, Macs with Apple silicon, and Linux ([docs/install.md](docs/install.md)). It carries
  its own Python, ferric and the versions in `uv.lock`, and the xTB binary, so nothing has to be installed first. It
  opens on a finished example and says on the first start which engines the system lacks: Vina, off Linux. Closing it
  with a run computing asks whether to let the run carry on. The `desktop` workflow builds, installs and uses it on all
  three systems, and a release attaches the installers.
- Runs started from Bench, and `smeltery submit` on macOS, now work without `/proc`. Bench identified its processes
  through it, so on macOS and Windows every live run would have been declared lost. psutil answers there; it is a
  dependency on those systems only, and Linux is unchanged.
- On Windows a run no longer stops at its second SCF, and Bench can show its log: both read files with `os.pread`,
  which Windows does not have.
- The interface builds from a checkout on macOS and Windows. `Markdown.tsx` and `markdown.ts` are one file name on
  their disks; the parser is now `parseMarkdown.ts`.
- The `bench` extra includes `pdb2pqr`. `smeltery bench --demo` seeds pipelines with a `.pdb` pocket, which need
  `pdb2pqr30` before they can be planned or previewed.
- `tests/test_core_record_conformance.py`: every record smeltery writes (converted prebuilt runs, a job's failed
  record) passes attestation's conformance suite (`attestation_schema.conformance.check_run_dir`), the check
  attestation's ledger quarantines on, so a non-conforming record fails here rather than in a user's `attest runs
  scan`. attestation's `cross-repo` workflow also runs it against attestation's current schema.
- `FieldInteraction(guess_from=...)`: start an SCF from a converged density (ferric's `run_rhf(dm0=...)`) instead of a
  fresh MINAO guess -- `"leg"` runs the field leg from the vacuum leg of the SAME pose, `"pose"` also runs each pose
  from the previous one. **It defaults to `"off"`, and the measurement says to leave it there.** On benzoic acid at
  def2-svp (156 bf, a pocket-like 3-charge field) the carried density is a WORSE starting point than MINAO, twice
  over and in both directions: the field leg went 10 -> 17 iterations (11.2 -> 15.0 s) warm from vacuum, and the
  vacuum leg 10 -> 18 (11.2 -> 15.7 s) warm from field, with energies agreeing to 2e-12 Ha. MINAO is built for the
  molecule, whereas a converged density solves the *wrong* Hamiltonian -- the pocket field here is ~0.48 Ha of
  perturbation, not a small step -- and DIIS spends iterations unlearning it. ferric's own `warm_start` module is
  written for an optimizer's SMALL geometry steps, which is not this. `"pose"` is **refused in the constructor**,
  not attempted: a pose is a rigid motion, the AO basis moves with the atoms, and the carried density is not
  idempotent in the new overlap, so ferric rejects it on the electron count (measured: 9.93 of 10 electrons on a
  20-degree rotation, 63.42 of 64 on a 15-degree one). That needs the Löwdin re-orthonormalization inside
  `warm_start`, which `run_rhf` does not expose. The knob is kept, off, with its tests, so the next person does not
  re-derive this; `settings()` gains `guess_from` only when it is not `"off"`, so every existing digest is unchanged.
  `_climb` passes `dm0` only when a density exists, so the stubs other suites patch over `scf` keep working.
- **The ferric floor is now rc13**, which brings the engine's own DF-guess pre-stage: a cheap density-fitted SCF
  runs first and its density seeds the exact SCF. That is the real version of what `guess_from` was reaching for --
  a better starting guess computed by the engine for this molecule, rather than one carried from a neighbouring leg
  whose Hamiltonian differs -- and it is why `guess_from` stays off. Measured on one PLB cdk8 `lig_39` vacuum leg at
  def2-svp (544 bf), both builds reading ONE geometry file: rc12 took **21 exact iterations and no pre-stage**;
  rc13 ran **21 fitted iterations plus 10 exact**. Those counts are not interchangeable -- ferric's reported
  `iterations` covers the exact stage only, so "10 vs 21" is not a halving of total work. Wall clock on that file was
  **266 s for rc13 against at most 730 s for rc12**, a ratio of up to 2.7x; the rc12 figure is an upper bound because
  its window was contended, so treat the speedup as "large, between roughly 2x and 2.7x" rather than a single
  number. Both builds returned **-1359.1626824275**, identical to every printed digit.
  rc13 is transparent at smeltery's settings: `examples/mwe_benzoic.py` reproduces its ΔΔE (+1.8097, +5.0243
  kcal/mol), its SEMs, its cut and its run record hash `run-c7233163cee5` exactly; the committed PLB tyk2/PCM result
  tests pass on it; and on one fixed geometry rc13 returns the same energy from five guess/threshold combinations
  (DF on and off, `density_conv` 1e-8/1e-10/1e-12), spread **0.000e+00 Ha**, matching an independent PySCF reference
  to 10 digits. Density fitting never touches the converged Fock for RHF: `certificate["approximations"]` is empty,
  and the aux basis is applied to the pre-stage only.
  **A measurement lesson, recorded because it cost real time:** the rc12-vs-rc13 timings first taken for this change
  were invalid. The harness rebuilt the ligand with RDKit inside each environment instead of reading one file, and
  `MMFFOptimizeMolecule` is unconverged (rc=1) under RDKit 2026.03.6 but converged (rc=0) under 2026.09.3 -- two
  conformers **5.08 Å apart**. The resulting 3.4e-4 Ha "rc12 vs rc13" energy gap was two different molecules, not
  two builds, and was wrongly attributed to the engine; re-measured on one file the two builds agree exactly, so
  there is no residual. Compare builds only on legs that read ONE geometry file, and take a wall clock only on an
  uncontended machine -- the first re-measurement was itself spoiled by two sessions benchmarking at once (load 21
  on 12 cores).
- `[given_poses]`: a pose stage in which **every candidate keeps its own supplied conformer**, paired by one shared
  rigid motion (the same rotation and translation about one pivot, applied to all of them), instead of copying the
  parent's common core. It exists because `[poses]` (`PairedPoses`) needs a common core and so cannot pair a
  *topology change* — an analogue that deletes or inserts a linker atom. Forced onto the parent's core such an
  analogue is placed one bond out and clashes with the receptor: measured on PLB cdk8 `lig_28`, which deletes an
  amide carbonyl and sits 2.93 Å from the receptor in its own crystal pose, yet failed PoseBusters'
  `minimum_distance_to_protein` in 5 of 6 core-copied poses. The pairing and the rng draw are those
  `scripts/run_plb_ddE.py` used for the committed cdk2 and tyk2 results, so those series reproduce through
  `smeltery run`. `settings()` reports `pairing = "shared_rigid_motion"`, which enters the input digest, so a
  shared-motion ΔΔE can never share a digest with a core-copied one; the two are different quantities. New tier
  `given_poses` (`docs/tiers/given_poses.md`), new `candidate_poses` hook slot, and `[structure]` beside such a hook
  now supplies only the field and receptor instead of docking the parent.
- **Bench's pipeline editor: blocks filling the funnel's named places.** `/pipelines/<name>/editor` shows the
  palette, the ladder and the inspector side by side. The funnel's phases are fixed in code, so there are no wires:
  the ladder is the frozen inputs row, one card per stage the run executes (the implicit electron-parity gate
  included) and the cut, with a radio group of named places between them ("after Pocket field, before MMFF94 energy
  and strain"). Choosing a place is what makes the palette's verdicts mean anything: each block then says either that
  it fits that place or why it does not, naming the place every time. A block reads what it takes and gives in
  words rather than artefact keys, and the inspector names the engine, the build of it installed here, what the
  block asks that engine for, what reads it, what each knob accepts and what reuse an earlier config projects --
  labelled with which config that was, so no count reads as a measurement of the run in front of you. Where MMFF94
  strain is measured over a core that paired poses pinned, the card states it in one sentence and offers the two
  outcomes `[poses] relax_unmapped` actually has, with the one in force marked. `POST /api/pipelines/ladder` and
  `/api/pipelines/palette` serve it (`smeltery.gui.blocks`); the step workspace at `/pipelines/<name>` is unchanged
  and links to it.
- **Bench's run view: every result is clickable through to what produced it.** A new Trace tab on a run
  (`/run/<id>/trace`) walks from an analogue's paired ΔΔE to the poses behind it, from a pose to that pose's SCF
  log, and from any stage of the ladder to the settings, engine and build it ran under, with one panel beside the
  work that the number just clicked names and takes focus in. Each pair carries both of the cut's comparisons, so
  which of the two it failed is readable rather than only that it was not resolved, and the verdict itself is
  `GET /api/runs/<id>/resolved`, the funnel's own predicate. The ladder reads its per-stage seconds from
  `GET /api/runs/<id>/lineage`, which is the only route that serves them. What the record cannot answer is said and
  not drawn: no row claims a stage was computed here or served from the store, because `results.reuse` is written
  and no route serves it; the recompute control is off with the route it would need named beside it; a record with
  no funnel says it holds no list of stages rather than showing an empty ladder; and a staged config that was never
  named is told apart from one that has gone from beside the run. `GET /api/runs/<id>/stages` now also carries what
  each stage takes and gives, in the method catalog's own words (`Method.needs`, `provides`, `summary`), so the
  ladder reads in sentences rather than artefact keys.

### Changed
- **A stored stage is keyed by the code that ran, not by smeltery's whole source.** The stage and per-SCF keys hashed
  every `.py` of the package -- 239 files, `bench/` and `gui/` among them -- so a release that changed only a Bench
  view emptied every user's store. They now carry `code: TRACED`, and each entry keeps the sha256 of the smeltery
  files the stage actually ran (`smeltery.code_trace`, the mechanism `measure_item` already used), so an edit to code
  a computation never touched leaves it reusable. **Existing entries are not lost:** one whose stored identity is
  exactly this process's was computed by the package on disk now, and is adopted into its new key with no
  recomputation, on a lookup and in bulk with `smeltery cache adopt`. It is carried over under the whole-package
  manifest, as strong as the entry it came from and no stronger; new entries are traced, so a store narrows as it is
  used. A store whose smeltery has already changed cannot be adopted (the old bytes are gone) and is reported as
  skipped.
  Recording what ran needs `sys.monitoring`, so the narrow key is Python 3.12 and later; on 3.11, and wherever
  no tool slot is free, a trace is the whole package, which is coarser and never stale, so a UI change still
  invalidates a store there.
- **A result that is not a measurement is kept and never served.** `checkpoint.put` runs before the convergence
  check, so the store took every failed rung and handed it back to every later run: one bad afternoon became the
  permanent answer. Entries now carry an outcome class; a leg that did not converge and one the clock ended are
  stored, reported, and recomputed, while the run's own `calcs.partial.jsonl` still replays them so the remedy ladder
  is unchanged. A non-terminal entry no longer holds a key's one file against the run that finally converges.
- **A method declares what it measures and what may be ranked on it, separately.** `MethodSpec.quantity` becomes
  `measures` (the physical quantity, and the only axis `Method.comparable_rigour` compares on) plus `ranks_on` (what a
  downstream cut may consume) and `rank_evidence` (the correlation that settles which it is). `gfn2` measured
  `dE_int`, the same name and unit as the ab-initio field tiers, while `Gfn2.produces()` writes `E_gfn2`, a total
  energy whose ordering against DFT is Spearman 0.011 (n = 20); `forcefield` did the same for `E_mmff`, and `docking`
  declared `docking_score`, which no tier produces (`Docking.QUANTITY` is `dock_score`). So the rigour ladder read
  GFN2 as a cheaper estimate of the number PBE measures. Each now names the quantity its own tier writes and ranks on
  nothing; `excited_states` measures `lambda_max_nm` and ranks on the derived `target_offset_nm`. `Method.quantity`
  stays as a compatibility name for `measures` (the API and the UI read it).
- **A tier that has not declared `is_delta_g` is refused rather than assumed.** `funnel.paired_delta` defaulted a
  missing declaration to True, and four shipped tiers (`Gfn2`, `ForceField`, `FieldInteraction`,
  `FieldDftInteraction`) had none at all, so the guard against differencing a rank-only score never fired for any of
  them. The attribute is now required by the `Tier` protocol, every tier declares it, and an undeclared tier raises
  `IncomparableError` naming the missing declaration. `catalog`'s `is_delta_g` reports `None`, not `true`, for a tier
  that has not said.
- **A systematic floor answers only for the settings it was measured at.** `tiers.MeasuredAt` records the method,
  functional and basis behind a floor and `floor_at_settings` returns `None` for any other combination, so GFN2's
  0.825 kcal/mol can no longer be read as a floor for a calculation it was not measured on.
  `methods.catalog.tier_floor_at(key, knobs, quantity)` asks a tier for its floor AT a pipeline's own knobs, instead
  of building it with none.

- `docs/tiers/paired_poses.md` records a constraint that was undocumented: when the parent is **docked**, prefer the
  **largest** member of the series as the parent, because an analogue's substituent must fit the room the parent's
  pose left. Measured on PLB cdk8: with a 26-heavy-atom parent the 30-heavy-atom analogues failed 6 of 6 and 5 of 6
  poses while the docked parent passed all 22 checks on all 6; making the largest member the parent cut failures from
  20 poses across 5 analogues to 7 across 3.
- The `attestation` extra moves to attestation-schema 0.3.0 (`>=0.3.0,<0.4`, was `>=0.1.0,<0.2`), published on PyPI
  2026-12-07 with attestation 0.5.1. It is the first release on PyPI with attestation.dataset/1, so `smeltery export
  dataset` works from a plain install and tests/test_dataset_record.py no longer skips in CI, and it carries the draft
  attestation.heartbeat/1 sidecar the job runners can write. compat/stack.toml and compat/constraints.txt pin 0.3.0, and
  the stack's attestation moves to the 0.5.1 release commit (3a554f5).
- `Gfn2.settings()` no longer records `xtb_path`. The plan digest hashes a tier's settings, so an absolute path gave
  one pipeline two identities on two machines: CI reads `/home/runner/.local/bin/xtb` where a container reads
  `/root/.local/bin/xtb`, and a pinned reference digest stops matching for a reason that is nothing to do with the
  chemistry. What the binary *is* keys the cache (`engines.key_identity`, the sha256 of the file); where it sits is
  provenance, and `engines.identity()` still records it for the run record.

### Fixed
- `smeltery.code_trace`: two traces open at once shared one list, so each recorded what the other ran. Temporal runs
  stage activities concurrently (`asyncio.to_thread`), so every stored manifest named code the computation never
  touched and an unrelated edit invalidated it. Traces are now per thread; a thread holding no trace of its own (a
  worker pool a traced computation started) still feeds every open trace, because over-recording costs a reuse while
  under-recording would serve a stale entry. An empty trace now means the whole package rather than no constraint at
  all.
- **`[cut]` can no longer be configured so that it cannot refuse to rank.** `Param` carries `min`, `exclusive_min`,
  `max` and `unit`, enforced in `Param.check`, which both the GUI and the CLI go through; `[cut] floor` is bounded at
  0.0 kcal/mol, `z` at 0.5 and `min_pairs` at 2. `_validate_cut` checked `keep` and `min_pairs` and never looked at
  `floor` or `z`, so `floor = -5.0` passed and left every pair resolved. `floor = 0.0`, which the shipped examples
  use, is unchanged.
- `tests/test_catalog_conformance.py`: for every wired method, the quantity it declares is one its tier produces, its
  tier says whether its numbers are free energies, a floor that is not `None` names the settings it was measured at,
  `ranks_on` is one of the method's own `provides`, and the stage sequence `build_plan` runs agrees with
  `execution_order()`. Every mismatch above reached a written plan because a declaration and the code disagreed and
  nothing compared them.
- **Tracing a dye on an excited-state run.** Clicking a name on Results asked every run for `dE_int`, which only a
  pocket run records, so each dye of a spectra run answered 409. The trace now reads the quantity the run ranked on,
  with its unit, and lists each molecule's own conformers instead of calling them paired poses.
- `PairedPoses`'s default MCS search now runs on **heavy-atom** graphs and extends the core to hydrogens, as the
  known-core branch already did (#161). The exact MCS is exponential in graph size, so the explicit hydrogens roughly
  doubled the node count: PLB cdk8 `lig_39` vs `lig_30` (30 heavy atoms each, 53 with H) refused at
  `mcs_timeout_s` of 10, 30 and 90 s on a core the heavy-atom search finds in about five seconds, and the error
  advised raising a timeout that could not help. The core found is the same core — over 15 parent/analogue pairs the
  heavy-atom search returned a core of the same size in every case, and the committed `examples/mwe_benzoic.py`
  pairs, the danuglipron halogen fixtures and the pose ensembles they build are bit-identical. On a pair whose ring
  is symmetric the search may now pick a different symmetry-equivalent match of equal size (verified injective,
  element- and bond-preserving, and copied exactly onto the parent); no committed fixture does.
- A failed job's error message is truncated in the **middle** rather than at 300 characters (`jobs.py`, #163).
  smeltery's most useful messages name the problem first and the remedy last, so the old tail-truncation reliably
  deleted the one sentence a reader acts on — "use relax_unmapped=True" vanished from a `PoseGeometryError` whose
  per-pose detail ran long, which also made `tests/test_mcp_server.py` fail depending on how many poses were bad.
  The message stays bounded at 300 characters and the elision is visible.
- **The `docking` and `structure` examples plan again, and their records were re-measured.** Both docked
  ethanol, the smallest candidate, so propanol's and butanol's uncovered atoms were embedded in vacuum on its pose
  and landed inside the pocket: G10 refused them at 0.16 to 0.72 A from a charge, and neither shipped config could
  be planned from its own folder. They now dock butanol, the largest, which plans on all 15 seeds where ethanol
  planned on none. The verdicts moved with the geometry (ethanol +0.20 +/- 0.13, propanol +0.02 +/- 0.07, still
  UNRANKED), and `tests/test_prebuilt.py` now asserts that every shipped config plans instead of skipping a stage
  refusal. The `docking` job installs the pinned xtb release, so the GFN2 tests and `benzoic-funnel`'s gate are
  exercised rather than skipped.

### Added
- `smeltery floor measure RESULTS... [--models A B] [--json OUT] [--provisional]` (`smeltery.floor_measure`,
  docs/superpowers/specs/2026-11-28-measure-field-floor-design.md): the charge-model sensitivity floor of the paired
  ddE from stored per-pose energies of any number of PLB-style systems, pooled (per-system floors, max, median, min,
  spread, df-weighted shift SD). It reproduces L6 (cdk2 1.257) and L11 (tyk2 0.667 kcal/mol) from the committed
  results. `--provisional` returns a `ProvisionalFloor` (`measured` always False, source begins `PROVISIONAL, NOT
  MEASURED`, lists its systems) only with at least 3 systems within 1.5x; with the two that exist it refuses (exit 3).
  No third system was measured, `FieldInteraction.systematic_floor` is still None, and docs/limits.md gains U3, not an
  L-row.
- Generator rejections in the run record (docs/superpowers/specs/2026-11-28-generator-rejections-in-the-record.md). A
  config's `[generation] file` (written by `smeltery.generate.record.write_generation`) adds a leading `generate` row to
  `results.funnel` -- raw outputs in, candidates out, a count per closed rejection reason, at most 50 rejected SMILES --
  plus `results.generation_in` and `ext.smeltery.generation` in the core record (the frozen schema is untouched). The
  dataset export gains `smeltery.generation` file metadata for such runs, `GET /api/runs/{id}/attrition` serves the
  stages and the rejections, and the Bench Results page shows "Where candidates were lost". Records with no generation
  step are unchanged.
- Per-pose SCF resilience (docs/superpowers/specs/2026-11-28-scf-resilience-design.md, docs/troubleshooting.md). The
  danuglipron halogen scan never gave a paired ddE because 7 SCFs failed on F and Cl analogues and a failed SCF stopped
  the run. `[field_interaction]` takes `on_scf_failure = "drop"` (default `"raise"`, unchanged): a pose that fails
  every rung of the bounded remedy ladder (now at most 5 rungs, and a new `guess = "minao" | "hcore"` knob; ferric has
  no damping option; `tiers.DEFAULT_SCF_LADDER` is a ready ladder) is recorded and never retried, a failed vacuum leg
  skips its field leg, and a plain run pairs over the poses that converged for both the analogue and the parent. The
  record gains `results.dropped_poses`, `pose_index`, `pairing` (poses requested, `n_pairs` per analogue, each failed
  pair with its reasons) and the run prints a `dropped:` line per failure. `[cut] min_pairs` (default 3 after a drop):
  an analogue with fewer pairs is listed under `results.cut_unrankable`, and the cut claims no survivors. `paired_delta`
  now refuses a non-finite per-pose value instead of differencing it. A finished SCF, failures included, stays in the
  checkpoint, so a rerun does not repeat it. `[charge_sensitivity]` refuses a plain run with dropped poses.
- Campaign jobs write a heartbeat, `RUN_DIR/attestation/heartbeat.json` (`attestation.heartbeat/1`, attestation-schema
  0.3.0), from both backends (`smeltery.liveness`): a first beat when the job starts running, then one as each SCF line
  is logged and each stage completes, throttled to one write per 15 s and never raising; the process removes its own
  beat when it is done with the job. `attest runs status` and `runs watch` read it as liveness evidence for jobs in
  flight. A plain `smeltery run` writes none. docs/jobs.md#heartbeatjson, tests/test_liveness.py.
- A pinned compatible set and a ferric compatibility matrix (roadmap 46, docs/compatibility.md,
  docs/superpowers/specs/2026-11-20-compat-matrix-design.md). `compat/stack.toml` pins ferric, attestation-schema and
  mcp for smeltery's environment (equal to uv.lock's, enforced by tests/test_compat_stack.py) and attestation by full
  commit in its OWN environment -- one environment cannot hold both today (attestation-schema `<0.2` vs
  `>=0.2.0`; both sides already use mcp 2.3.0); `compat/constraints.txt` is its generated constraints file, for
  `uv pip install -c`. A new `stack` CI job installs exactly that pair and runs the cross-server transcript against
  it. `scripts/compat_matrix.py` tests one smeltery against one ferric per fresh venv (every other dependency pinned to
  that smeltery's uv.lock, ferric as an override), running the engine-calling tests and the example, and renders
  docs/compatibility.md from the cells; the new `compat` workflow runs it weekly, on demand and on every tag for each
  ferric release the floor admits plus ferric main's nightly wheel, and uploads the regenerated page as an artifact
  (it never commits).
- Cross-server agent transcript (roadmap 27, docs/cross-server.md): `tests/cross_server/test_agent_transcript.py`
  drives smeltery's MCP server (on the fake engine) and attestation's `attest-mcp` over stdio as an agent does. It
  submits two screens of one campaign, polls them to completion, then asks attestation for what is in flight, the
  scan, the family's ranking, each run's provenance (a dirty ferric build stamp becomes `dependencies dirty: ferric`)
  and a claim check. It writes a JSON-lines transcript. A new CI job, `cross-server`, installs attestation from git
  into its own `uv tool` environment, never smeltery's, requires the test to run, and uploads the transcript.
- `smeltery export hf SRC -o OUT` (`smeltery.hub_export`, docs/dataset-export.md): a Hugging Face–loadable folder from a
  dataset directory or a Parquet export -- the source byte for byte under `OUT/dataset/`, each split's partitions as
  Parquet, a generated dataset card (`README.md`: license when stated, `configs`, `dataset_info.features`, columns with
  units, provenance) and `croissant.json` (Croissant 1.0: a FileObject per file with the export's own sha256, a
  RecordSet whose fields are the Parquet columns, W3C PROV naming each source run, its core-record sha256 and the
  ferric builds its rows state). Needs pyarrow only; the license is never invented (`--license`, else the record's,
  else "not stated"). `--push OWNER/NAME` (new `hub` extra, huggingface_hub) is a dry run unless `--confirm`, re-checks
  every file against croissant.json and refuses a folder with no stated license; `export hf push FOLDER OWNER/NAME`
  uploads one written earlier.
- A campaign job may carry an `arm` and the submitter's own `ext` namespaces (`smeltery.jobs.campaign_spec(...,
  arm=, ext=)`, `check_spec`, docs/jobs.md "arm and ext"). The local backend hands them to the run (`smeltery run
  --arm NAME --ext-json JSON`), so they are in the core record the FIRST time it is written, in every terminal state:
  a finished record is never rewritten, since its bytes are what `settle`, a dataset's `source_runs[].record_sha256`
  and a ledger scan hash. An arm must be a label (`^[A-Za-z0-9_.:-]+$`) and an ext namespace may not be `smeltery`
  (the run's own). smeltery still has no arm of its own, so every run outside a job is unchanged. A run that IS an
  arm also states the scalars its family's arms are compared on -- `best_paired_ddE` and `mean_paired_ddE`
  (`core_record.arm_metrics`), label-free, direction `min`, derived from its own results. `SMELTERY_BACKEND=temporal`
  carries neither and refuses such a spec at submit rather than dropping it, as the contract requires.
- `smeltery al run` (`smeltery.al`, docs/active-learning.md): an active-learning loop. An external `Proposer`
  (`propose(history, n) -> [SMILES]`, optional `fit`) proposes candidates, smeltery scores them through the funnel as
  an ordinary campaign job (ceiling, stage reuse and `cancel` all apply — no second execution path), and the scores
  feed back. `--budget` caps the loop's total predicted CPU-hours; a built-in dependency-free `PoolProposer`
  (`--pool FILE --seed K`) ships for demos and tests. Each iteration is recorded as one attestation **family
  `al:<loop>`, arm `iter-NNN`**, so `attest runs compare al:<loop>` ranks the iterations by a shared `best_paired_ddE`
  metric (the proposer's learning curve). A canonical `al-manifest.json` pins every iteration's run dir and
  core-record sha256, and a stopped loop resumes from it. Canonical-SMILES dedup across iterations. Needs the
  `attestation` extra to group the records.
- `smeltery export dataset RUN... -o DIR` (`smeltery.dataset_record`, docs/dataset-export.md): a dataset DIRECTORY
  with an `attestation.dataset/1` record (draft schema) -- the table, its `--split`s, then `attestation/digests.json`
  (whose sha256 is the content digest), then `attestation/dataset.json` naming each source run's core record by the
  sha256 of its `run.json`. `--dataset-id`, `--version`, `--name`, `--license` (SPDX; null by default, never smeltery's
  own code license). Every row's `ferric_git_sha` is checked against its run's core-record ferric `build_sha`. A
  dataset directory is immutable: `smeltery export split KIND DIR -o NEWDIR` writes a new version with the split
  added, and `ExportDataset`/`export split verify` accept a dataset directory (checked against its record first; a
  split by name; `dataset_sha256=` pins the digest; `lineage_entries()` gives a training run's `data[]`). Needs
  attestation-schema >= 0.2.0, not yet released; with 0.1.0 it refuses naming that version and its tests skip.
- Target definition files are a documented format (`smeltery.target_file`, docs/targets.md): `schema_version = 1` plus
  only `[pocket]`/`[[pocket.site]]`, `[structure]`, `[docking]`, `[gates]`, each checked by `smeltery run`'s own
  validator; an unknown section or key, a missing or other version, or a missing pocket file is refused with the
  reason. `smeltery target check FILE` runs the check; example: `examples/targets/two_site_pocket.toml`. MCP's
  `target` now requires `schema_version`.
- MCP `screen_candidates` / `estimate_cost` take `relax_unmapped` (default: the target class's `true`). The description
  says what turning it off risks (the pose geometry check may refuse substituted analogues); an override is listed in
  the plan's `overrides` and written into the screen's `config.toml` (the value, plus a comment naming the override).
  The class default now also reaches docked screens (`[poses] relax_unmapped`), which previously got the tier's own
  default (`false`).
- Resumability and cancellation (`smeltery.reuse`, docs/jobs.md "Resumability"): every stage of a run gets a content
  digest over its upstream output, its settings and the code identity (smeltery's source bytes, ferric's build), and
  a resubmitted identical campaign reuses the measurement and any analysis an earlier run completed, from a
  per-workspace content-addressed store (`ROOT/.smeltery/stages`, used by local campaign jobs and by
  `smeltery run --stage-cache DIR` / `SMELTERY_STAGE_CACHE`). Never reused across ferric builds, nor from a dirty or
  unverified one; a corrupted entry is detected by digest and recomputed; concurrent writers cannot corrupt the store.
  A reused stage is recorded in `results.reuse` / `ext.smeltery.reuse` and `steps/NN-<stage>/stage.json` (which run,
  which digest); the output is otherwise byte-identical. A run logs completed stages to `OUT/stages.partial.jsonl`,
  so a cancelled or failed job's record lists them (`ext["smeltery.job"].stages_completed`) and a resubmission reuses
  them; `smeltery status` and MCP's `run_status` / `screen_candidates` report reused stages.
- `smeltery mcp`: an MCP server (official `mcp` SDK, the new optional `mcp` extra) with four intent-shaped tools for
  an agent with no quantum chemistry -- `screen_candidates` (plans and submits a screen through the campaign
  `JobBackend`, returning a handle at once; `dry_run=True` returns the plan and its cost without submitting),
  `run_status` (state plus per-stage progress where the run leaves enough on disk to tell), `explain_drop` (which
  stage dropped a molecule, on what number, against what threshold and systematic-error floor, read from the run's
  own record) and `estimate_cost` (CPU-hours, candidates and memory from `smeltery.cost`, null with a reason when it
  cannot price the settings). Defaults come per target class from a data table
  (`src/smeltery/data/target_classes.toml`), each justified from this repository's own tier pages and cost
  measurements, so no caller picks a basis set. Guardrails: `SMELTERY_MAX_CPU_HOURS` and `SMELTERY_MAX_CANDIDATES`
  (via `smeltery.settings`) refuse a submission above the ceiling -- an unpriceable screen counts as over it -- and
  the refusal says to pass `confirm=True`. Expected refusals reach the caller verbatim; anything else is logged and
  answered generically. See `docs/mcp.md`.
- Campaign jobs: `smeltery submit CONFIG --out RUN_DIR` returns at once, and `smeltery status / cancel / result
  RUN_DIR` follow the job (`smeltery.jobs`, the `attestation` extra). Two implementations of attestation-schema's
  `JobBackend` behind `SMELTERY_BACKEND`: `local` (default; a capped task on Bench's SQLite queue under its own
  supervisor, sharing `SMELTERY_MAX_RUNS`, no server) and `temporal` (the existing `PipelineRunWorkflow`, started
  without waiting). The backend owns `RUN_DIR/attestation/state.json` (`attestation.state/1`: JCS, atomic, under a
  `flock`, history checked against the state machine), and every terminal job has a core record: a complete run's own,
  or a minimal `failed`/`cancelled` record. `smeltery worker` (local) settles jobs whose process ended.
  `tests/test_job_backends.py` runs one conformance suite against both backends (the temporal leg needs a server).
  See `docs/jobs.md`.
- `smeltery serve` (Bench, the repo's one server, with a backend choice) and `smeltery worker` (the worker for that
  backend: a local supervisor loop, or one Temporal process polling both `smeltery-tasks` and `smeltery-pipeline`),
  configured by `SMELTERY_BACKEND`, `SMELTERY_TEMPORAL_ADDRESS`, `SMELTERY_TEMPORAL_NAMESPACE`, `SMELTERY_TASK_QUEUE`,
  `SMELTERY_PIPELINE_QUEUE`, `SMELTERY_HOST`, `SMELTERY_PORT`, `SMELTERY_ROOT`, `SMELTERY_WORKERS`,
  `SMELTERY_THREADS_PER_WORKER`, `SMELTERY_TASK_CONCURRENCY` and `SMELTERY_MAX_RUNS` (flag, then variable, then default;
  one pure resolver, `smeltery.settings`; a bad value exits 2 naming the variable). `task-worker`, `temporal-worker` and
  `run --temporal --host/--task-queue` keep working and now read the same variables; `run` and `temporal-worker` gain
  `--namespace`. `compose.yaml` gains an opt-in `temporal` profile (Temporal dev server plus a `smeltery worker`
  service); the Dockerfile takes an `SMELTERY_EXTRAS` build argument. See `docs/temporal-runs.md`.
- `smeltery export parquet|arrow RUN... -o FILE`: finished runs as one columnar dataset, one row per (ligand, target,
  tier), with scores and units and floors from the tiers' own declarations, the paired ddE, the funnel decision, and
  provenance columns (run id, `record_sha256`, smeltery and ferric versions, ferric build commit, dirty flag and
  provenance level). Units and the schema version are in the file's key-value metadata. pyarrow is the optional
  `dataset` extra, with a wheel smoke check; see `docs/dataset-export.md`.
- `smeltery export split scaffold|target|verify`: train/valid/test splits of an exported table as versioned JSON
  artifacts (kind, algorithm version, seed, parameters, the table file's SHA-256, row identities per partition).
  Byte-identical for the same table and seed; loading against a changed table raises. Scaffold splits use RDKit Murcko
  scaffolds and refuse without RDKit. `smeltery.dataset_torch.ExportDataset` reads the table for a PyTorch
  `DataLoader` (feature and target columns, tier/decision filters, split partition, transform hook); torch is the new
  optional `torch` extra, with a wheel smoke check.
- The core run record (`attestation.run/1`, v1-DRAFT): with the new optional `attestation` extra (attestation-schema,
  attestation-schema 0.1.0 from PyPI; Python >= 3.11) every finished run also writes `OUT/attestation/run.json`
  through the schema's own writer, with a manifest of OUT and one `steps/NN-<stage>/` per funnel stage, beside the
  unchanged `run-<digest12>.json`. `smeltery record core OUT` converts an existing run. Dependencies, ferric included,
  go through one identity ladder (`record.package_identity`); a conda/distro install is now INFERRED, not VERIFIED.
  Mapping and the schema findings: `docs/core-record.md`.
- The core run record follows attestation-schema `314e4ff` (pin moved from `93bb5ab`): `code` carries `version`,
  `provenance` and `evidence`; metrics carry `unit` and `labels` (`paired_ddE.mean|sem|n` labelled by analogue,
  `stage.*` by stage, ddE in `kcal/mol`); an undefined value (a one-pose sem, an unranked cut's count) is `"NaN"`, not
  omitted; docking's seed list is recorded; dependencies carry `source`; `history` is `[]`; timestamps go through
  `format_timestamp`; a run that mixed ferric builds records ferric as `unknown`. The `attestation` extra now installs
  on Python 3.11 too. The golden core record changed accordingly. Findings disposition: `docs/core-record.md`.
- The core run record follows attestation-schema `f809522` (pin moved from `314e4ff`): `history` is `null` (the schema
  moved curves to a digest-bound `attestation/history.jsonl` sidecar; smeltery has none); a run whose rows came from
  more than one smeltery commit records `code` as `unknown` with `git_sha: null` and `evidence` naming each commit and
  its row count (`danuglipron-halogen`); `dependencies[].source` uses the schema's closed vocabulary (Python and distro
  installs are `system`, conda-family installs `conda`, a wheel from a URL `null`); rdkit and numpy unidentified by a
  converted record carry `evidence` instead of being empty entries; `core_record.wire_value` is gone in favour of
  `attestation_schema.spell_value`; a failed/cancelled job's record writes `history` and `dependencies` as `null`
  unconditionally. The golden core record changed accordingly. Findings and open items: `docs/core-record.md`.
- The core run record follows the **frozen** `attestation.run/1` (attestation `9fb7eed`, attestation-schema 0.1.0; the
  extra requires `attestation-schema>=0.1.0,<0.2`: attestation-schema 0.1.0 from PyPI, no git pin and no preinstall step in the wheel smoke or CI). `config` is the campaign
  config the run read (the staged `config.toml`, by its recorded digest), the same with and without a job; the derived
  `inputs` moved to `ext.smeltery.inputs`; a conversion that cannot observe the config writes `{}` and says why in
  `ext.smeltery.config_unobserved`. `smeltery run --run-id` names the run. `dependencies[].source` gains `url:<url>`
  (credentials and query stripped, `#sha256=` kept) and `hg+`/`svn+`/`bzr+` (from PEP 610's `vcs_info.vcs`). The golden
  core record changed accordingly. Findings resolved at the freeze and v2 candidates: `docs/core-record.md`.

### Changed
- **The release workflow keeps the GitHub Releases page in step with PyPI.** After the publish, a `github-release`
  job creates (or, on a re-run, updates) the tag's release: notes are the tag's own `CHANGELOG.md` section
  (`scripts/release_notes.py`), assets the published wheel and sdist (`scripts/github_release.sh`). The same notes
  check runs before the build, so a tag whose section is missing, empty or undated fails before anything reaches
  PyPI: date the section (`## [X.Y.Z] - YYYY-MM-DD`) before tagging. 0.1.0's release had been written by hand,
  with no files attached. The logic is attestation's (attestation PR #74).
- `smeltery export` tables are `smeltery.schema_version` 2: new columns `family` and `core_record_sha256` (sha256 of
  the run's core `attestation/run.json`, null without one), and `run_id` is the core record's run_id (a job's
  `--run-id`), no longer always `input_digest[:12]`, which remains derivable from `input_digest`. A core record
  that lists the legacy record with another sha256 is stale and refuses the export. CI's test job installs the
  `dataset` extra, so the Parquet/Arrow tests no longer skip there.
- Campaign jobs (`smeltery.jobs`) use `attestation_schema.state` for `state.json`, its lock, `settle` and the terminal
  record; smeltery's own copy is deleted. `read_state` returns a `StateFile` (`--json` prints its `to_dict()`), a
  malformed file raises `StateFormatError`, `IllegalTransition` is the schema's `IllegalTransitionError`, and ending a
  job is `settle`'s alone. The job's run_id now names its complete record too (the runner passes `--run-id`; Temporal
  passes `RunInput.run_id`), and settle fails a job whose record is not its own. The Temporal backend passes the
  workflow's start and close times to settle. `ext["smeltery.job"]` is `{backend, job_id, stages_completed}`: the
  message lives in `state.json` only. Without `flock` (Windows) state writes are refused. Docs: `docs/jobs.md`.

### Fixed
- A Temporal campaign job's `state.json` is written before its workflow starts. A worker that picked the workflow up
  first found no job, so `campaign_begin` skipped submitted -> running and the history read submitted -> failed (or
  complete). A workflow that fails to start takes the state away again, so the directory can be submitted again.

## [0.1.0] - 2026-11-09

The first release with the migrated tiers (#31). Everything below landed since 0.0.1.

### Added
- Bench: a web app (React + FastAPI) for the whole funnel, with a workspace, a starting point, file picking, reports
  and comment threads (#119, #120, #121).
- Durable runs under Temporal (`smeltery run --temporal`) and the danuglipron halogen scan run as a pipeline, with a
  method registry (#120, #122).
- Marimo GUI: results, grid, pose and pipeline views, a static HTML report, and run outputs (pose SDFs, per-pose
  values, receptor) with a decisions file (`smeltery.gui`, `smeltery.decisions`).
- Tiers: `rescoring` (ScoringProvider), `forcefield` (MMFF and OpenMM/OpenFF Sage), `qmmm` (real covalent cut),
  `surface_esp`, `designability`, `docking`, and a PBE/D3 interaction tier with water-free binding fields (#117).
- Providers: structure (PDB, AlphaFold DB, Boltz-2), property, scoring and potential (ANI-2x, AIMNet2) interfaces,
  a provider registry with entry points and a conformance suite, and a licence table (#16, #21, #22, #23, #24, #25).
- `smeltery run`: config-driven campaigns that start from a target (`[structure]`), dock the parent, report
  per-stage counts and apply a strain gate (#17).
- Gates: PoseBusters before any quantum tier, an always-on pose geometry gate, and a refusal to difference
  rank-only scores (#15, #21).
- Scaffold-growth candidate generator (DiffSBDD).
- Docs: one page per tier with a registry test, measured limits with a test that every limit has a number and a
  source, a golden-path guide, a worked example, a campaign page for danuglipron, and a glossary.
- Benchmarks: PLB experimental ddG set with provenance, paired ddE versus experiment on cdk2 and tyk2, pocket
  charge-model comparisons, an MM/GBSA baseline, a PCM lane, and ChEMBL assay-to-assay variability (#26, #27, #28, #29).
- Golden-path smoke test with a per-gate mutation sweep (#33).
- Bench run views: a per-pose table with CSV export and a values figure toggle, dropped poses on the Overview, and
  the SCF log in the pose explorer (RUN-001, RUN-002, RUN-003, RUN-004).
- Decisions in Bench: bulk keep/drop, and export to CSV and SDF (RUN-006, RUN-007).
- Compare runs side by side, including per-candidate ddE when they share a parent, with explicit "not run" rows
  (RUN-010, CMP-002).
- Run records carry a `schema_version` and are read tolerantly, record the git remote and branch, and self-hash so
  `smeltery verify-run` can detect tampering; `smeltery inspect` and `smeltery diff-run` read them (API-010,
  PROV-001, PROV-002, ENT-015, CLI-008).
- Report context: the systematic floor stated alongside every ddE, the measured limits that applied to the run, and
  a snapshot of comments and decisions (SCI-005, SCI-010, RUN-011).
- Pose export: enriched SDF properties (ddE, tie group, survivor, gates, decisions) from Bench and
  `smeltery export-sdf`; a PyMOL session export (PROV-004, STR-009, PROV-005, STR-010).
- Candidate import and export: CSV and SDF in, candidates out (GEN-008, GEN-009).
- Pipeline lifecycle in Bench: rename, clone, bundle download and bundle import, with zip-slip and zip-bomb guards
  (WS-011, WS-013, WS-014, ENT-006).
- The file picker shows each file's size, mtime and sha256, and pipeline issues are grouped by step (WS-004, WS-010).
- A documented, contract-tested method extension path, with per-method floor status, a tier doc per method, reset to
  built-in, and pipeline links (MET-001, MET-002, MET-003, WS-012).
- Notebook: file attachments and markdown entries (STU-003, STU-004).
- Operational endpoints `/livez` and `/readyz`, with the readiness sqlite probe owned by the task-queue adapter
  (OPS-004).
- `smeltery backup` and `smeltery restore`, with a hash manifest and consistent sqlite snapshots (OPS-008).
- Worker health: task heartbeat age with a stalled marker, per-task memory limits with peak RSS tracking (descendants
  included), and OOM tasks that are killed and never retried (HPC-004, HPC-002).
- Bounded task retries with backoff (HPC-003).
- CLI run flags: `plan.json` written on failure, `--fail-on-unranked` (exit 4), and a refusal to overwrite a
  completed run (CLI-001, CLI-007, CLI-009).
- Structure checks on the PDB in the active-site view, and status markers in the forest view that do not rely on
  colour alone (STR-001, A11Y-002).
- Empty states that say what to do next, human-readable error messages, and campaign progress on the home page
  (A11Y-006, A11Y-007, STU-006).
- A troubleshooting guide generated from the code's own error messages (Q-009).
- A bootstrap test for the SEM, and a glossary (SCI-004, Q-008).

### Changed
- The version is derived from the git tag (#48).
- `FieldInteraction` and `SurfaceEsp` pass the SMILES net charge to ferric.
- The danuglipron experiment and its tools moved in from ferric and are frozen; smeltery reads no ferric checkout
  (#13).
- `PairedPoses` reports which limit an MCS timeout hit.
- Structure fetch provenance is recorded outside `input_digest`, so re-fetching the same structure does not change a
  run's identity (SCI-007).
- Artifact digests are validated when a record is read (ENT-006, PROV-009).
- Cancelling a task kills the whole process group, not just the parent (HPC-005).
- The frontend typecheck covers every tracked file under `ui/`, including the `gen:api` script, and a test fails if a
  new file escapes both tsconfig projects (Q-005).

### Fixed
- The Temporal ddE workflow's heartbeat and resume (67 of 87 rows were self-inflicted failures) (#122).
- Intermittent "database is locked" from the Bench sqlite adapters: WAL, a 30 s busy timeout, and connections that
  are closed.
- The PoseBusters gate segfault on CPython 3.12.11 and later (#68).
- A failing `pdb2pqr30` shim is now treated as "not installed" (#50).
- Exact-float comparisons in the tyk2 result tests.

## [0.0.1] - 2026-10-05

### Added
- First release: a tiered screening funnel that ranks only what it can resolve, built on paired differences
  against a parent (ddE) with an SEM and a systematic floor.
- PyPI packaging, installable from the index and identified when installed, released on a version tag through
  Trusted Publishing.

[Unreleased]: https://github.com/mgoldey/smeltery/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/mgoldey/smeltery/compare/v0.0.1...v0.1.0
[0.0.1]: https://github.com/mgoldey/smeltery/releases/tag/v0.0.1
