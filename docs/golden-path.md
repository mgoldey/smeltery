# Golden path: from target to a decision-ready, shareable run

One page for an end user or an ELN integration. Every step is one command.

## 1. Scaffold

```sh
smeltery golden init --out myrun.toml --parent "lead" --parent-smiles "..."
```

Edit `myrun.toml`: add analogue SMILES under `[candidates]`, and (optionally) a pocket file / structure spec.

Or start from a pipeline that already works and change it in the same command
([pipelines.md](pipelines.md)):

```sh
smeltery new myrun --from benzoic-rhf --add 4-Me="Cc1ccc(C(=O)O)cc1" --set cut.keep=1
```

## 2. Plan first (no SCF, seconds)

```sh
smeltery run myrun.toml --plan
```

Checks poses, pocket, parity, digest. Fix config errors (exit 2) here.

## 3. Run

```sh
OPENBLAS_NUM_THREADS=1 smeltery run myrun.toml --out out/myrun
```

Writes `out/myrun/run-<digest>.json`, pose SDFs, receptor, and prints the cut (survivors / tie groups / UNRANKED).

A run exits 0 even when the cut is UNRANKED; add `--fail-on-unranked` to exit 4 instead (in-process runs, not
`--temporal`). `run` refuses an `--out` that already holds a `run-*.json` record; pass `--force` to rerun into it.
An interrupted run (crash, kill, cancel) has no record yet: rerun the same command and it resumes from
`OUT/calcs.partial.jsonl`, computing only the SCFs that had not finished (`--force` starts it over instead).
With `--plan --out`, a failed plan still writes `plan.json` (`"status": "error"`, `stage`, `message`).

## 4. Inspect

```sh
smeltery golden open out/myrun
```

Opens the GUI (results, grid, pose, pipeline) and Avogadro 2 on the receptor + first pose. Or individually:

```sh
smeltery gui out/myrun
smeltery avogadro out/myrun
smeltery report out/myrun -o out/myrun/report.html
```

## 5. Edit a molecule and screen it

Avogadro is an editor, not only a viewer. Change a molecule there -- add a substituent, delete a linker atom,
drag a torsion -- save it beside the export (cjson or SDF, hydrogens included), and bring it back:

```sh
smeltery avogadro import out/myrun/avogadro/4-Br.sdf --into pipelines/mine --given-poses --poses-from out/myrun
```

That adds it to `[candidates]` and writes its geometry into a geometry SDF in smeltery's own atom order
(`AddHs(MolFromSmiles(smiles))`), with provenance saying it was drawn by hand, in which file, and which candidate
it was edited from.

`--given-poses` is what makes the run use the drawn conformer: it switches the pipeline to
[`given_poses`](tiers/given_poses.md), the one pose stage that takes a supplied geometry. Two consequences, both
deliberate:

* every candidate then needs a conformer, so `--poses-from RUN` fills the rest from that run's pose 0 (without it,
  a seeded ETKDG embedding, which no run measured -- the record says which each one is);
* the quantity changes. A shared-rigid-motion ddE is **not** comparable with a core-copied one, so a run after this
  switch cannot be put beside the run you exported.

Without `--given-poses` the candidate is added by SMILES and the pipeline's own pose stage runs as before: the
geometry file is still written, as the record of what was drawn, but the run does not use it.

A 2-D drawing is refused. It would otherwise reach an SCF as a flat molecule and come back with a number.

## 6. Decide

In Bench, the run's **Decisions** tab (or "Decide on these candidates" at the foot of **Results**): set
`keep`/`reject`/`hold` with a reason and **Record**. Each row shows its own mean +/- SEM and whether the cut kept
it, so the judgement is made beside the number. This writes `out/myrun/decisions-<digest>.json`, separate from the
run record.

## 7. Iterate

**Start the next round**, at the foot of Decisions (or of **Proposals**, to take proposed candidates with you).
Bench creates a new pipeline from this run's config, copies the decisions file into it, writes the `[decisions]`
reference, and opens on its candidates. The original run is never changed.

By hand, the same thing is two steps: copy the decisions file next to the next config, and add

```toml
[decisions]
file = "decisions-<digest>.json"
```

Either way, rejected candidates are dropped before posing and the new record lists them under
`results.decisions_in.excluded`.

## 8. Share / ELN

```sh
smeltery golden bundle out/myrun -o myrun-bundle.zip
```

The zip contains the run record, poses, receptor, decisions, and `report.html` (generate it first with `smeltery report`).

## Long / interrupted work

Use a durable Temporal run instead of a bare `smeltery run`. Start the Temporal server, a pipeline worker, then the run:

```sh
docker run -d --name temporal-dev -p 7233:7233 -p 8233:8233 temporalio/temporal:latest server start-dev --ip 0.0.0.0
smeltery temporal-worker --workers 6 --threads-per-worker 1 &    # runs the SCFs
smeltery run myrun.toml --out out/myrun --temporal --workers 6    # starts, or resumes, and waits
```

Re-running the same command resumes: finished SCFs are read back from `out/myrun/calcs.jsonl`. The options, the remedy
ladder, `[run] scf_timeout_s`, exit codes and the pairwise pose drop are in [temporal-runs.md](temporal-runs.md).

There are two different workers. `smeltery temporal-worker` runs the SCFs of a `run --temporal` (queue
`smeltery-pipeline`). `smeltery task-worker` runs Bench's shell tasks (queue `smeltery-tasks`), for example the
`smeltery run` command a dashboard submits:

```sh
smeltery task-worker &                      # one shell
smeltery dashboard out/ --port 8123         # centralized view + task submission
```

A Bench launch on the Temporal task queue submits `smeltery run ... --temporal` as a task, so it needs both workers.

## Provenance

Every run record carries the ferric commit, settings, input digest, and (when used) the decisions file sha256. `out/` is the unit of sharing: copy it, bundle it, or point an ELN at it.
