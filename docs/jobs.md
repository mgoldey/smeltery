# Campaign jobs: `smeltery submit / status / cancel / result`

A campaign job is one `smeltery run CONFIG --out RUN_DIR`, submitted and left to run. `submit` returns at once; the
other three commands look at the job later, from any shell. It implements attestation-schema's job-backend contract
(`attestation_schema.jobs.JobBackend`: `submit`, `status`, `cancel`, `result`) in `smeltery.jobs`, and needs the
`attestation` extra (attestation-schema 0.3.0 or later, below 0.4, from PyPI).

```sh
smeltery submit pipeline.toml --out runs/r1      # stages the config into runs/r1, prints the job id, returns
smeltery status runs/r1                           # submitted | running | complete | failed | cancelled, when, why
smeltery cancel runs/r1                           # idempotent: a finished job's status comes back unchanged
smeltery result runs/r1                           # the record's status and path: exit 0 complete, 1 failed or
                                                  # cancelled, 3 not finished yet
```

`status`, `cancel` and `result` take the run directory: its `attestation/state.json` names the backend and the job.
`--json` prints state.json (`StateFile.to_dict()`). A refusal (a run directory that already holds a run, a bad
setting) exits 2.

**POSIX only.** `state.json` is written under `flock`, which Windows does not have: there every state write (submit,
transition, settle) is refused with `StateLockUnavailableError` and nothing is written; reading a `state.json` works.

## Backends

`SMELTERY_BACKEND` (or `--backend` on `submit`) picks one; both take the settings in
[temporal-runs.md](temporal-runs.md#environment-variables).

| | `local` (default) | `temporal` |
|---|---|---|
| Needs | nothing beyond the `attestation` extra: no server | the `temporal` extra and a Temporal server |
| A job is | a task on Bench's SQLite queue (`ROOT/.smeltery/bench/tasks`) running `python -m smeltery.jobs _run`, under its own detached supervisor | a `CampaignRunWorkflow` execution (the one `run --temporal` runs: one activity per stage, [temporal-runs.md](temporal-runs.md#one-workflow-per-campaign-one-activity-per-stage)); the job id is the workflow id |
| Runs it | the task's supervisor, started at submit when a run slot is free | `smeltery worker` with `SMELTERY_BACKEND=temporal` (its pipeline queue) |
| Concurrency | `SMELTERY_MAX_RUNS`, shared with Bench's launched runs: a job is a capped task, and shows in Bench's task panel | `SMELTERY_WORKERS` SCFs at once in the workflow |
| Tiers | any `smeltery run` config | the RHF field-interaction tier only, as `run --temporal` |
| Job metadata | `ROOT/.smeltery/jobs/jobs.sqlite` (`ROOT`: `--root`, `SMELTERY_ROOT`, else Bench's default) | the Temporal server |
| A crashed worker | the job ends `failed` (its supervisor died, or its process was killed) | its activity is retried on the next worker (heartbeat timeout); the job does not fail |
| `cancel` | marks the task cancelled and ends its process group (SIGTERM, SIGKILL after 2 s) | a running job: cancels the workflow, which stops the running stage (an SCF child is killed) and settles the job cancelled; terminated if it has not stopped within `heartbeat_s + 10` s (at most 70 s). A job no worker has started is terminated at once |

The local job's runner moves the job to `running`, runs `smeltery run RUN_DIR/config.toml --out RUN_DIR` in its own
process, and settles it. What it cannot settle (a cancel, a kill, a supervisor that died) is settled by whoever looks
next: `status`, `cancel`, `result`, or `smeltery worker` (local), which settles every job whose process ended every
few seconds, so a crashed job gets its record even when nobody asks. A Temporal job's workflow writes its own state:
its first activity moves state.json to `running` (the worker's clock) and its last settles it -- `complete`, `failed`
naming the stage and its cause, or `cancelled` -- writing the failed or cancelled record, so the outcome is on disk
whether or not anyone looks; Temporal's history holds the scheduling, never the only copy of an outcome. A look
(`status`, `cancel`, `result`) still settles a job the workflow could not (a terminated workflow, one started before
the workflow settled jobs itself), passing the workflow's own times, when a worker first took it (`started_at`) and
when it closed (`ended_at`); settle is exactly-once, so the two never disagree, and `run.json` stays authoritative
(the contract's own text since attestation `9fb7eed`).

## The run directory

```
RUN_DIR/config.toml, inputs/        the campaign config, staged at submit; relative paths resolve against RUN_DIR
RUN_DIR/run-<digest12>.json ...     what `smeltery run --out` leaves (docs/gui-contract.md)
RUN_DIR/attestation/state.json      the job's state (below), owned by the backend
RUN_DIR/attestation/run.json        the core record, at every terminal state
RUN_DIR/attestation/digests.json    the manifest the record binds
```

`submit` refuses (JobExistsError) a run directory holding `state.json` or `run.json`: resubmission is a new run
directory. In Python, `smeltery.jobs.campaign_spec(config, run_dir, arm=..., ext=...)` stages a config and returns
the `JobSpec`, whose `config` is the staged campaign config and `family` its `campaign` (another family is refused by
`check_spec`: `smeltery run` names the family after the config).

### arm and ext

A submitter may name an `arm` and its own `ext` namespaces, and the local backend **hands them to the run**
(`smeltery run --arm NAME --ext-json JSON`), so they are in the core record the FIRST time it is written, in every
terminal state -- a finished record is never rewritten, because its bytes are what other readers hash. `check_spec`
holds them to what is honest: an arm is a label (`^[A-Za-z0-9_.:-]+$`, a key readers group and compare runs by),
smeltery has none of its own so an arm is always the submitter's, and an `ext` namespace maps to an object and may
not be `smeltery`, which is the run's own. A named arm also makes the run state the scalars its family's arms are
compared on (`best_paired_ddE`, `mean_paired_ddE`; [core-record.md](core-record.md)). The schema's own
`terminal_record` already carries the spec's arm into a failed or cancelled record.

`SMELTERY_BACKEND=temporal` carries both the same way: they travel in the workflow's input (`RunInput.arm`,
`RunInput.ext`) to its record stage, which hands them to the same `core_record.emit_core_record`, so the complete record
states them at its first write; `RUN_DIR/temporal/job.json` keeps them beside the config, so a failed or cancelled
record (written by the workflow or by a look) carries the arm too. `smeltery run --temporal --arm NAME --ext-json
JSON` works for the same reason. `smeltery al` ([active-learning.md](active-learning.md)) is the one caller that
uses both.

### run_id

The submitter owns it (`--run-id` on `submit`, `JobSpec.run_id`; default a fresh 12-hex name): the handle,
`state.json` and the core record in every terminal state carry the same one. The runner hands it to the run
(`smeltery run --run-id=<id>`; on Temporal, `RunInput.run_id`, which the record stage uses), and `settle` ends a
job `failed` if the record in its run directory names another run_id, family or config. The input digest is in the
record's `ext.smeltery.input_digest`.

The default is not `input_digest[:12]`, which would make two jobs of identical inputs share a run_id (re-executions,
in the schema's terms). That digest covers the plan, not the config: the floor a tier measures, the point charges the
pocket or a field builder yields, the docked poses' settings and every tier's `settings()` (tool versions the tiers
probe, such as `xtb --version`). Computing it at submit means `build_plan` in the submitting process: structure
preparation (a network fetch), docking, the pocket, the gates and those probes, i.e. most of a run's non-SCF work,
done twice, and done on the submitting machine, whose tool versions may differ from the worker's, so the digest at
submit could disagree with the one the run records. A caller that wants re-executions grouped passes the same
`--run-id`.

### `state.json`

The spec's `attestation.state/1`, **owned by `attestation_schema.state` since attestation `9fb7eed`**: its reader
(`read_state`, returning a frozen `StateFile`), writer (`init_state`, `transition`, `settle`), lock (`state_lock`) and
the minimal terminal record (`terminal_record`) are the schema package's, and `smeltery.jobs` only calls them. The
format did not change when they moved. JCS-serialized (RFC 8785, no trailing newline), replaced atomically (temporary
file, fsync, `os.replace`) under an exclusive `flock` on the `attestation/` directory:

```json
{
  "backend": "local",
  "history": [
    {"at": "2026-11-19T15:37:19.777219Z", "state": "submitted"},
    {"at": "2026-11-19T15:37:20.124245Z", "state": "running"},
    {"at": "2026-11-19T15:37:20.619766Z", "state": "complete"}
  ],
  "job_id": "817549d48ac9",
  "message": null,
  "run_id": "07693d07e8b9",
  "schema": "attestation.state/1",
  "state": "complete",
  "updated_at": "2026-11-19T15:37:20.619766Z"
}
```

Exactly these keys. `history` starts at `submitted`, is append-only, every adjacent pair is an allowed transition
(`attestation_schema.can_transition`; an illegal one is refused and writes nothing), its times never go backwards (a
Temporal server's clock is clamped to the last entry), and its last entry is `state` at `updated_at`. `message` says
why the job ended when it did not complete (the run's last error line, "supervisor lost: ...", "the workflow was
terminated", or that the manifest was refused for a symlink); it lives here only, not in the record. The file is kept
after the run ends. `read_state` refuses a file that breaks any of this (`StateFormatError`, a `ValueError`) rather
than guessing; `transition` refuses an illegal or terminal move (`IllegalTransition`, the schema's
`IllegalTransitionError`): ending a job is `settle`'s, which also guarantees its record.

### Terminal records

Every terminal record carries the job's `run_id`, `family`, `arm` (the submitter's, null without one) and `config`
(the campaign config the job was given), whoever wrote it, and its `status` is never null.

- **complete**: the record `smeltery run` writes (`smeltery.core_record`; see [core-record.md](core-record.md)), given
  the job's run_id; smeltery's derived `inputs` and the input digest are in `ext.smeltery`, with the reuse provenance
  (`ext.smeltery.reuse`) when stages were reused.
- **failed / cancelled**: the schema's minimal record (`attestation_schema.state.terminal_record`, written by
  `settle`): the job's identity and config, `started_at` (when it began running, null if it never did), `finished_at`
  (the same instant as the terminal `state.json` entry), the manifest of whatever it left (none, if a symlink refused
  it; the message says so), no metrics, `history`, `seeds` and `dependencies` null (the writer did not observe the
  run's environment), and `ext["smeltery.job"]`: `backend`, `job_id`, `stages_completed`. Producer `smeltery jobs`;
  `code` is smeltery's identity, and when the backend wrote it rather than the run, it is at most `inferred` and
  `evidence` says so.
- A record already in the run directory decides the terminal state: a cancel that races completion ends `complete`,
  so `state.json` and `run.json` never disagree. A run that exited 0 without writing its record ends `failed`, and so
  does one whose record is not the job's (another run_id, family or config).
- `ext["smeltery.job"]["stages_completed"]`: the stages the run had completed when it stopped, in order, each with
  its digest and whether it was reused (read from `RUN_DIR/stages.partial.jsonl`, below), or null when the run left
  no stage log (a Temporal job of the old `PipelineRunWorkflow` type; `CampaignRunWorkflow` logs its stages too).

### `heartbeat.json`

`state.json` changes only on a transition, so a job hours into its measurement looks the same as a hung one. Since
attestation-schema 0.3.0 a running job also has `RUN_DIR/attestation/heartbeat.json` (`attestation.heartbeat/1`, a
draft sidecar), written by `smeltery.liveness` through the schema's `HeartbeatWriter` from the process doing the work,
in both backends:

- a first beat when the job moves to running (the local runner, or the Temporal `campaign_begin` activity);
- a beat as each SCF line is logged (a plain run's `calcs.partial.jsonl`, a Temporal activity's `calcs.jsonl`), with
  `step` = the SCF lines this process has logged for the job;
- a beat as each stage completes (`stages.partial.jsonl`).

Writes are throttled to one per 15 s and never raise. The process removes its own beat when it is done with the job
(the local runner after the run, the Temporal `campaign_settle` activity); a beat another worker wrote is left, and
`attest runs status` reads beats only for jobs in flight. There is no timer thread: an old beat means the run has not
reached its next SCF or stage, which during one long SCF is expected, so it is evidence, never a verdict. A plain
`smeltery run --out OUT` (no `state.json`) gets no heartbeat. `attest runs status` uses a fresh beat as its
`idle_basis` and reports `pid_alive`; `attest runs watch` reports `went_stale` / `resumed` / `died` from it.

## Resumability: resubmitting reuses completed stages

A local job runs `smeltery run ... --stage-cache ROOT/.smeltery/stages`: resubmitting an identical campaign (into a
new run directory, as every submission is) reuses every stage an earlier job in the workspace completed, and
recomputes the rest. The full design is in `smeltery.reuse`'s docstring; in short:

| Stage | Reused? | Why |
|---|---|---|
| structure, docking, poses, pocket, parity, gates | no: recomputed every run | their output is geometry and files built deterministically from the inputs; it is digested (`plan_digest`) and is the measurement's upstream |
| the measurement tier (`field_interaction`, `field_dft_interaction`) | yes | the SCFs: where the time goes |
| the cut | no: recomputed | arithmetic on the measurement, cheaper than a lookup; digested |
| an analysis | yes, unless it builds fields with an outside program | `[charge_sensitivity]` runs pdb2pqr, whose build smeltery cannot verify |

**Digest: a block's identity.** A stage's key is the sha256 of its name, its upstream (the measurement: the digest of
every candidate's exact poses, the per-pose values recorded so far, the point charges and their provenance; an
analysis: everything it can read, the record's inputs, tiers and results so far, with timings and file paths dropped),
its settings (the tier's `settings()`, or the analysis's section), **the engines it declares it drives, each by what
names its build, and the task it asks them for**, plus Python, numpy, RDKit and ferric's build. Changing one setting
therefore invalidates exactly that stage and every stage after it.

* **Engines.** A tier declares `engines` (names in `smeltery.engines.ENGINES`) and a `task`
  (`smeltery.engines.TASKS`). A binary engine is keyed by the **sha256 of its file**, not by the version string it
  prints: `xtb 6.7.1` from conda, from apt and from source are three programs under one string, and the string pins
  none of them. The hash does not cover the shared libraries the binary loads or its parameter files, and the
  provenance sentence says so. A Python engine is keyed by `record.package_identity`'s ladder, the same one ferric
  goes through. `smeltery cache status` prints each build.
* **Task.** A single point, a geometry optimization and a frequency are different blocks of one engine, not one block
  with a hidden switch, so they key apart. An excited-state molecule's geometry optimization and its spectrum are one
  engine on one molecule and were told apart only by the stage name a caller passed.
* **Not smeltery's own source.** The key carries `code: TRACED` and the entry keeps the sha256 of the smeltery files
  the stage actually ran, and the modules those import by name (`smeltery.code_trace`); an entry is served only while
  those bytes are unchanged. Before this the key hashed every `.py` of the package -- 239 files, `bench/` and `gui/`
  among them -- so a release that changed only a Bench view emptied every user's store.

**What counts as identical.** Conservative: stages are reused or stored only when ferric's identity is VERIFIED
(`ferric.__build__`, a git install, or an index release) and clean, **and the same question answers for every engine
the stage declares**. A dirty ferric build, or one only inferred from a checkout, is never reused and never stored
(the record says why: `results.reuse.why_not`, and per stage `why`). A declared engine that is not installed, whose
file cannot be read, or whose distribution is only inferred (a conda rebuild) refuses reuse for the stages that
declare it, and only for those: a stage driving ferric alone is unaffected by an unverifiable xtb. Different builds
never share a stage.

**What is not a measurement is not served.** An entry carries an outcome class. A leg that did not converge and one
the clock ended are stored, reported by `smeltery cache status` and by the record, and recomputed rather than handed
to every later run; within one run the remedy ladder still replays them from `OUT/calcs.partial.jsonl`.
`smeltery cache prune` deletes them.

**Carrying a store across this change.** An entry made under the old whole-package key is adopted, with no
recomputation, when its stored identity is exactly this process's -- `smeltery_source_sha256` included, which says the
package on disk now is the package that computed it. It is then stored under its new key with the whole-package
manifest as its code: reusable while nothing in smeltery changes, exactly as strong as the entry it came from and no
stronger, because nothing can say which files an untraced entry read. It happens on a lookup, and in bulk with
`smeltery cache adopt`. A store whose smeltery has ALREADY changed cannot be adopted -- the old bytes are gone, and
inventing a manifest would serve a stale result -- and `adopt` reports those entries as skipped with that reason.

**Declaring the build a pipeline needs.** `[run] require_engines = { xtb = "6.7.1" }` (or
`smeltery run --require-engine xtb=sha256:<hex>`) reads the installed engine and refuses the run before any work when
it is not that build. It sits in `[run]`, so it never moves `input_digest`. A version pin cannot refuse a rebuild of
that version, which is what `sha256:` is for; a build whose `--version` names no version is refused as unreadable
rather than passed, and an engine that is absent is told apart from one that answers nothing.

**A block's own build.** A pin in `[run]` covers every stage that drives that engine, which is what a whole-run
upgrade wants. A funnel does not upgrade as a whole: MMFF, Vina, xtb and ferric move on their own schedules, and a
fork that changes one stage's engine should not discard the cached work of every other stage. So a block may pin its
own build in its own section -- `[field_interaction] require_engine = "0.1.0rc15"`, or a table
(`require_engine = { xtb = "6.7.1" }`) where a stage drives more than one engine. A block's pin wins over the run's
for the engine it names and leaves the run's other pins alone, and naming an engine the block does not drive is
refused rather than ignored, because a pin nothing enforces reads as protection and is none.

Two blocks that pin one engine to two builds are refused before any work: one machine has one build installed, so
the run cannot satisfy both, and finding that out at the second of the two stages wastes everything before it.

Like the run's, a block's pin never moves `input_digest`. It is not a knob of the tier: it is taken out of the
section before the tier is built and before a hook-bearing method's section goes into the inputs.

**Seeing the store.** `smeltery cache status | adopt | prune | drop` reads a store (`--store DIR`, or
`SMELTERY_STAGE_CACHE`): what it holds by stage and outcome, how much of it is keyed by the code that ran, and this
install's engine builds.

**The store** is per workspace and content-addressed, `ROOT/.smeltery/stages/<k[:2]>/<k>.json`, rather than a search
of earlier run directories: those live anywhere, can be moved, edited or deleted, and keep no per-stage output in a
form that can be put back. Each entry holds its key document, the output and the output's sha256, and where it came
from. Writes are whole-file-then-hard-link (the first complete entry of a key wins, so concurrent resubmissions never
corrupt it); every read re-derives both digests, and an entry that fails is set aside (`*.corrupt-*`), reported and
recomputed, never trusted. `smeltery run --out OUT --stage-cache DIR` (or `SMELTERY_STAGE_CACHE`) uses a store
directly; a plain `smeltery run` without either neither reads nor writes one. The Temporal backend does not use the
store (its workflow resumes SCF by SCF within one run directory instead).

**Recorded honestly.** With a store, the run record carries `results.reuse` (in the core record:
`ext.smeltery.reuse`; per stage in `steps/NN-<stage>/stage.json` under `reuse`): per stage its digest, upstream and
output digests, `reused`, and `reused_from` (the run_id, its run directory, the entry's digest and time). A reused
stage's output is the stored one, so the run record, `calcs.jsonl` and the pose files are byte-identical to the run
that computed it except for that provenance, the timestamps and the wall-clock seconds (a reused measurement is
never timed: its funnel row says `seconds: null`). Core metrics are unchanged.
`tests/test_stage_reuse.py` holds this to account.

**With the per-SCF checkpoint.** Two layers: the stage store is consulted first, for a whole completed stage across
runs; on a miss the measurement runs with `OUT/calcs.partial.jsonl` (`smeltery.checkpoint`), which resumes an
interrupted measurement of the same OUT leg by leg; once it completes it is stored. A crash mid-measurement costs only
its unfinished SCFs on a rerun into the same OUT; a resubmission after the measurement finished costs none.

**Per SCF, across runs** (`smeltery.scf_reuse`). The stage key covers every candidate at once, so one candidate more
(an active-learning iteration: the reference plus a new batch) used to rerun every SCF, the reference's included, and
a measurement interrupted in one run directory was lost to a resubmission into another. On a stage miss each SCF leg
is now looked up on its own key: the sha256 of the molecule exactly as ferric reads it (the xyz text, comment line
included, and the net charge), a field leg's point charges (a vacuum leg has none, so it is shared across pockets),
the rung, the tier's settings (without the field's provenance: the charges themselves are keyed), and the same
engines, task, identity and refusal as a stage (its code manifest is the measurement's own open trace: everything that
ran before a leg finished is a superset of what that leg depended on, and nothing that ran after it can have
influenced it). Same key, same SCF: it is not run. Legs live in the stage store's `scf/` directory,
in the same entry format, written the moment each SCF finishes, so a killed job's finished SCFs are reused by the
resubmission into a new run directory. Order: the run's own checkpoint, then the leg store, then ferric. The record
says what was reused and from where in `results.reuse.scf` (`ext.smeltery.reuse.scf`): `computed`, `stored`,
`reused`, and per reused leg its candidate, pose, leg, rung, key and `reused_from` (the entry's digest, run_id, run
directory and time). A reused line in `calcs.jsonl` is the line first logged, with this run's candidate and pose, and
the original computation's `seconds`.

## Cancellation

`smeltery cancel RUN_DIR` (or `cancel` on the backend):

- **local**: the task is marked cancelled and its process group gets SIGTERM, then SIGKILL after a grace. `smeltery
  run` runs inside the runner's own process, in that group, so the signal ends the run itself (and any SCF in it).
- **temporal**: a running workflow is cancelled: the cancel reaches the running stage's activity at its next
  heartbeat, a score activity kills its SCF child's process group before it reports cancelled (every activity is
  started with `WAIT_CANCELLATION_COMPLETED`, so the workflow waits for that), and the workflow settles the job
  `cancelled` and ends `CANCELED`. It is terminated only if it has not stopped within the grace, or if no worker had
  started it.

While it runs, `smeltery run --out` appends each completed stage to `RUN_DIR/stages.partial.jsonl` (fsync'd, one
line per stage, removed once the run record is written). A stage is stored for reuse only after it completes, so a
cancel that lands mid-stage leaves every completed stage reusable and the interrupted one not; the cancelled record
lists the completed ones (`stages_completed`). `smeltery status RUN_DIR` prints them ("stages completed: ...",
"stages reused: N of M reusable"), and MCP's `run_status` reports each as done or reused; `screen_candidates` says
how many stages of a resubmitted screen will be reused (`reused_stages` of `reusable_stages`).

## What attestation-schema owns

Since attestation `9fb7eed` (attestation-schema 0.1.0), `attestation_schema.state` owns everything every backend needs
and `smeltery.jobs` once implemented itself: the `state.json` reader and writer, the cross-process lock, `settle`
("end exactly once; an existing record decides; record before state"; it also checks the record is the job's) and the
minimal terminal record. `smeltery.jobs` keeps what is smeltery's: the two backends, `check_spec`, the runner, and a
`settle` wrapper supplying its producer, `code` and `ext["smeltery.job"]`.

## Tests

`tests/test_job_backends.py` is one conformance suite run against both backends: state-machine legality, `submit`
returning at once with `submitted` written, a complete job, a failing one, `result` before completion, idempotent
cancel of a running job, cancel of one that never started, cancel of a finished one, a crashed worker, state.json's
exact contents (read back as a `StateFile`), and a record matching every terminal state: the job's run_id and config,
`ext["smeltery.job"]` exactly `{backend, job_id, stages_completed}`, and `finished_at` equal to the terminal history
entry's `at`; a record that is not the job's ends it failed. The campaign is a real `smeltery run` on the fake engine
(`tests/fake_ferric.py`), about a second per job. The temporal leg runs against the dev server at
`SMELTERY_TEMPORAL_ADDRESS` (default `127.0.0.1:7233`), or with `SMELTERY_TEST_TEMPORAL_LOCAL=1` against
`temporalio.testing.WorkflowEnvironment.start_local()` (which downloads the dev server on first use, or uses the
`temporal` binary `SMELTERY_TEST_TEMPORAL_CLI` names); otherwise it skips. Its crashed-worker case always skips: Temporal retries a crashed worker's work instead of failing the job.

`tests/test_stage_reuse.py` covers resumability and cancellation on the fake engine, counting its SCFs: an identical
resubmission runs none and matches the first record except for reuse provenance and timestamps; a changed setting
invalidates its stage and every one after it; another ferric build invalidates; a dirty build neither reuses nor
stores; a corrupted entry is recomputed; concurrent writers leave one valid entry; a job cancelled mid-analysis lists
its completed stages and its resubmission reuses the measurement only; MCP reports the reuse. The Temporal cancel leg
is `tests/test_temporal_campaign.py`'s (it needs a server).

`tests/test_temporal_campaign.py` covers the Temporal workflow itself: one activity per stage in its history, heartbeat
details on a running leg, a transient failure of a stage retried alone (the plan not rebuilt, no SCF re-run), a
deterministic failure not retried and settled `failed` by the workflow with its terminal record, a cancel reaching the
running leg and ending the workflow `CANCELED`, and an execution of the frozen `PipelineRunWorkflow` still finishing.
CI's `temporal` job runs it, `tests/test_temporal_run.py` and this suite's temporal leg against
`WorkflowEnvironment.start_local()` (`tests/temporal_server.py`) with `SMELTERY_TEST_TEMPORAL_REQUIRE=1`, so they
cannot pass by skipping.
