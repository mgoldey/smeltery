import { useMutation, useQuery } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { api, unwrap, type Schemas } from "../api/client";
import {
  ddeQuery,
  lineageQuery,
  perPoseQuery,
  resolvedQuery,
  reuseQuery,
  runConfigQuery,
  stagesQuery,
} from "../api/queries";
import { ScfLog } from "./ScfLog";
import { pairsOf, secondsWords, type Measured } from "./pairTests";
import type { Stage } from "./StageLadder";

/**
 * The one thing on the trace screen that every number opens: what produced it.
 *
 * Four bodies, one shape each, because a reader following a number down should meet the same furniture whichever
 * number they started from: a candidate's ΔΔE, one pose's SCFs, one stage, and the floor the verdict rests on.
 * Clicking a number selects it here and the heading takes focus immediately -- the heading names what was clicked
 * from the selection alone, so it changes before any fetch the body needs has come back.
 */
export type Selection =
  | { kind: "candidate"; candidate: string }
  /** `position` is the pose's place in the candidate's recorded poses, which is what `/calcs` and `/scene` take;
   * `pose` is the ORIGINAL pose index, which is what the pairing is done on. They differ only after a pairwise
   * drop, and both are shown, named, rather than one being passed off as the other. */
  | { kind: "pose"; candidate: string; pose: number; position: number }
  | { kind: "stage"; stage: string }
  | { kind: "floor" };

/** What the panel's heading says, from the selection alone: no fetch stands between a click and the heading. */
export function headingFor(sel: Selection, stages: readonly Stage[] | undefined): string {
  switch (sel.kind) {
    case "candidate":
      return `${sel.candidate}: where this number comes from`;
    case "pose":
      return `${sel.candidate}, pose ${sel.position}: the computations behind it`;
    case "stage": {
      const s = stages?.find((x) => x.stage === sel.stage);
      return `${s ? s.label : sel.stage}: what this stage did`;
    }
    case "floor":
      return "The floor, and what rests on it";
  }
}

/**
 * Whether a stage was computed in this run or served from the stage store, which is the question this ladder
 * exists to answer.
 *
 * Read at `GET /api/runs/{id}/reuse`, which serves the record's `results.reuse` block unchanged. Four answers, and
 * they are four different facts rather than degrees of one: the run was offered no store, so its record says
 * nothing; the stage is not cacheable, and `why` says what about it is not; it was run again on purpose, because
 * this run was asked to rather than serve it; it was computed here, with `published` saying whether it was stored
 * for a later run; or it was served, with the run it came from. A stage the block has
 * no entry for is the fifth, and says so rather than being drawn as computed.
 */
function Reuse({ runId, stage }: { runId: string; stage: string }) {
  const reuse = useQuery(reuseQuery(runId));
  if (reuse.isPending) return <p className="empty-state">Reading what this run reused…</p>;
  if (reuse.isError)
    return (
      <p className="empty-state" data-testid="reuse-unreadable">
        What this run reused could not be read: {reuse.error.message}.
      </p>
    );
  const body = reuse.data;
  if (!body.present)
    return (
      <p className="unrecorded" data-testid="reuse-no-store">
        <strong>No store.</strong> {body.reason ?? "This run's record says nothing about reuse."} A run offered no
        store reuses nothing, which is not the same as a run that was offered one and found nothing in it.
      </p>
    );
  const entry = (body.reuse?.stages as ReuseEntry[] | undefined)?.find((e) => e.stage === stage);
  if (!entry)
    return (
      <p className="unrecorded" data-testid="reuse-no-entry">
        <strong>No entry.</strong> This run&apos;s reuse block names no stage <span className="mono">{stage}</span>,
        so nothing here says whether it was computed or served.
      </p>
    );
  if (entry.cacheable === false)
    return (
      <p data-testid="reuse-not-cacheable">
        <strong>Computed here, and not cacheable.</strong>{" "}
        {entry.why ?? "the record gives no reason, which is itself worth knowing"}.
      </p>
    );
  if (entry.recomputed)
    return (
      <p data-testid="reuse-recomputed">
        <strong>Run again on purpose.</strong> This stage was in the store and this run was asked to run it
        anyway, so the number here was measured rather than served and can be compared against the stored one.{" "}
        {publishedWords(entry.published)}
      </p>
    );
  if (!entry.reused)
    return (
      <p data-testid="reuse-computed">
        <strong>Computed in this run.</strong> {publishedWords(entry.published)}
      </p>
    );
  const from = entry.reused_from ?? {};
  const digest = String(from.digest ?? entry.output_digest ?? "unrecorded").slice(0, 12);
  return (
    <p data-testid="reuse-served">
      <strong>Served from the store.</strong> Computed by run{" "}
      <span className="mono">{String(from.run_id ?? "unnamed")}</span>
      {from.run_dir ? (
        <>
          {" "}
          in <span className="mono">{String(from.run_dir)}</span>
        </>
      ) : null}
      , stage digest <span className="mono">{digest}</span>. Nothing was recomputed here.
      <Recheck runId={runId} stage={stage} timeless={entry.output_digest_timeless} />
    </p>
  );
}

/**
 * Run a served stage again, so the number it was served can be checked against a fresh one.
 *
 * This costs what the stage costs, so the button says that rather than reading as a refresh. The recheck lands in
 * a new directory beside the run: the record being checked is what the fresh number is compared against, so a
 * recheck that wrote over it would have verified nothing.
 *
 * The comparison is on `output_digest_timeless`, which the route names in its answer. A calc log carries each
 * SCF's `seconds`, so two identical measurements of one geometry never share a plain `output_digest` and a check
 * against that would report a difference every time.
 */
function Recheck({ runId, stage, timeless }: { runId: string; stage: string; timeless?: string | null }) {
  const start = useMutation({
    mutationFn: () =>
      unwrap(
        api.POST("/api/runs/{run_id}/stages/{stage}/recompute", {
          params: { path: { run_id: runId, stage } },
        }),
      ),
  });
  if (start.data)
    return (
      <span data-testid="recheck-started">
        {" "}
        Rechecking in <span className="mono">{start.data.out}</span>. When it finishes, compare its {stage} entry&apos;s{" "}
        <span className="mono">{start.data.compare}</span> with this one&apos;s
        {timeless ? (
          <>
            {" "}
            (<span className="mono">{timeless.slice(0, 12)}</span>)
          </>
        ) : null}
        .
      </span>
    );
  if (start.error)
    return (
      <span data-testid="recheck-refused">
        {" "}
        The recheck was not started: {start.error.message}
      </span>
    );
  return (
    <>
      {" "}
      <button type="button" data-testid="recheck" onClick={() => start.mutate()} disabled={start.isPending}>
        {start.isPending ? "Starting the recheck…" : `Run ${stage} again to check it`}
      </button>
    </>
  );
}

/** One stage's entry in `results.reuse`, as the record writes it. */
type ReuseEntry = {
  stage: string;
  cacheable?: boolean | null;
  /** The run was asked to run this stage rather than serve it, which is not the same as the store missing it. */
  recomputed?: boolean | null;
  why?: string | null;
  reused?: boolean | null;
  reused_from?: Record<string, unknown> | null;
  output_digest?: string | null;
  /** The digest to compare two measurements on: `output_digest` moves with each SCF's `seconds`. */
  output_digest_timeless?: string | null;
  published?: string | null;
};

/** What `published` says became of the write, in a reader's words. */
function publishedWords(published: string | null | undefined): string {
  if (published === "written") return "Stored for a later run.";
  if (published === "already_present") return "Another run had already stored this stage, and that entry stands.";
  if (typeof published === "string" && published.startsWith("failed"))
    return `It could not be stored for a later run: ${published.slice("failed: ".length)}.`;
  return "The record does not say whether it was stored for a later run.";
}

/** What this candidate's SCF legs cost, and how many came from the store. */
function ReuseScf({ runId }: { runId: string }) {
  const reuse = useQuery(reuseQuery(runId));
  if (reuse.isPending) return <p className="empty-state">Reading what this run reused…</p>;
  if (reuse.isError)
    return (
      <p className="empty-state" data-testid="reuse-unreadable">
        What this run reused could not be read: {reuse.error.message}.
      </p>
    );
  const body = reuse.data;
  if (!body.present)
    return (
      <p className="unrecorded" data-testid="reuse-no-store">
        <strong>No store.</strong> {body.reason ?? "This run's record says nothing about reuse."}
      </p>
    );
  const scf = body.reuse?.scf as { reused?: unknown[]; computed?: number } | undefined;
  if (!scf)
    return (
      <p className="unrecorded" data-testid="reuse-no-scf">
        <strong>Not per leg.</strong> This run&apos;s reuse block counts stages but no SCF legs, so whether an
        individual leg was served is not something its record says.
      </p>
    );
  const served = Array.isArray(scf.reused) ? scf.reused.length : 0;
  return (
    <p data-testid="reuse-scf">
      <strong>
        {served} SCF {served === 1 ? "leg" : "legs"} served from the store
      </strong>{" "}
      and {scf.computed ?? 0} computed in this run. The count is the whole run&apos;s, not this candidate&apos;s: the
      record keys legs by their own identity, which does not name a candidate.
    </p>
  );
}

/** Why the recompute control is off, in the one sentence a reader needs and the detail behind it. */
const RECOMPUTE_WHY = "no-recompute-why";

function Recompute() {
  return (
    <>
      <p className="controls">
        <button type="button" disabled aria-describedby={RECOMPUTE_WHY}>
          Recompute this stage into a new directory
        </button>
      </p>
      <p className="consequence" id={RECOMPUTE_WHY}>
        <strong>Why that control is off.</strong> No route recomputes one stage. It would be{" "}
        <span className="route">POST /api/runs/{"{id}"}/stages/{"{stage}"}/recompute</span>: relaunch this run&apos;s
        staged config into a new directory with this one key excluded from the store, then compare the two output
        digests. Nothing today can do that. <span className="mono">--stage-cache</span> has no per-key bypass, so
        re-running this config would be served from whatever entry this run wrote, verifying nothing, and{" "}
        <span className="mono">POST /api/runs/resume</span> is refused outright on a directory that already holds a
        run record — which this one does.
      </p>
    </>
  );
}

function Settings({ settings, from }: { settings: readonly { name: string; value: unknown }[]; from: string | null }) {
  return (
    <>
      {settings.length === 0 ? (
        <p className="lede" data-testid="no-settings">
          {from === null
            ? "This stage records no settings of its own: it has no tier, no config section and no gate switch, so the record holds an empty list and settings_from is null. Null means nothing was recorded, which is not the same as there being no settings, and the two are kept apart here."
            : "Nothing recorded."}
        </p>
      ) : (
        <dl className="kv" data-testid="stage-settings">
          {settings.map((p) => (
            <div key={p.name}>
              <dt className="mono">{p.name}</dt>
              <dd className="mono">{String(p.value)}</dd>
            </div>
          ))}
        </dl>
      )}
      {from === null ? null : (
        <p className="lede">
          Read from <span className="mono">{from}</span> of the record.
          {from === "tiers"
            ? " A tier's own recorded settings win over the config's section: they are what the stage ran under, and a tier records resolved values where a config may have named only a preset."
            : " This stage runs no tier of its own, so the values are the config section's as the record kept them."}
        </p>
      )}
    </>
  );
}

function StageBody({ runId, stage }: { runId: string; stage: string }) {
  const ladder = useQuery(stagesQuery(runId));
  const first = useQuery({ ...ddeQuery(runId) });
  const candidate = first.data?.rows[0]?.candidate;
  const lineage = useQuery({ ...lineageQuery(runId, candidate), enabled: candidate !== undefined });
  const stages = ladder.data?.stages ?? [];
  const i = stages.findIndex((s) => s.stage === stage);
  const s = i < 0 ? undefined : stages[i];
  if (!s) return <p className="empty-state">Reading this stage…</p>;
  const step = lineage.data?.steps.find((x) => x.stage === stage);
  const seconds = step?.seconds ?? s.seconds;
  return (
    <>
      <p className="lede">
        stage {i + 1} of {stages.length} · <span className="mono">{s.stage}</span> · kind{" "}
        <span className="mono">{s.kind}</span>
        {s.role ? (
          <>
            {" "}
            · role <span className="mono">{s.role}</span>
          </>
        ) : null}
        {s.rung ? (
          <>
            {" "}
            · catalog rung <span className="mono">{s.rung}</span>
          </>
        ) : null}
      </p>
      {s.summary ? <p data-testid="stage-summary">{s.summary}</p> : null}
      <h3>What it took and gave</h3>
      <dl className="kv">
        <div>
          <dt>Takes</dt>
          <dd>{s.takes.length ? s.takes.join("; ") : "nothing the catalog names for this stage"}</dd>
        </div>
        <div>
          <dt>Gives</dt>
          <dd>{s.gives.length ? s.gives.join("; ") : "nothing on: it passes its candidates through"}</dd>
        </div>
        <div>
          <dt>Candidates</dt>
          <dd>
            {s.unranked
              ? `${s.candidates_in ?? "?"} in, none ranked`
              : `${s.candidates_in ?? "?"} in → ${s.candidates_out ?? "none passed on"}`}
          </dd>
        </div>
        <div>
          <dt>Seconds</dt>
          <dd data-testid="stage-seconds">
            {seconds === null || seconds === undefined ? (
              <>
                Not recorded. Three different things are shown this way and the record does not distinguish them
                here: a stage that is never timed (neither the <span className="mono">parity</span> gate nor the{" "}
                <span className="mono">cut</span> passes through the call that times a stage, so neither has seconds
                anywhere in the record), a stage the stage log holds no entry for, and a stage served from the store,
                which is recorded with <span className="mono">seconds: null</span> rather than nought. Not nought:
                not measured.
              </>
            ) : (
              <>
                {secondsWords(seconds)}, read at{" "}
                <span className="route">GET /api/runs/{"{id}"}/lineage?candidate=</span> —{" "}
                <span className="mono">GET /api/runs/{"{id}"}/stages</span> reports it null for every row but the
                measurement.
              </>
            )}
          </dd>
        </div>
      </dl>
      <h3>Settings it ran under</h3>
      <Settings settings={s.settings} from={s.settings_from} />
      <h3>Computed here or served from the store</h3>
      <Reuse runId={runId} stage={stage} />
      <Recompute />
    </>
  );
}

function CandidateBody({
  runId,
  candidate,
  onPose,
}: {
  runId: string;
  candidate: string;
  onPose: (pose: number, position: number, el: HTMLElement) => void;
}) {
  const lineage = useQuery(lineageQuery(runId, candidate));
  const perPose = useQuery(perPoseQuery(runId));
  const ladder = useQuery(stagesQuery(runId));
  const l = lineage.data;
  const rows = (perPose.data ?? []).filter((r) => r.candidate === candidate);
  const measure = ladder.data?.stages.find((s) => s.kind === "measure");
  const step = l?.steps.find((s) => s.kind === "measure");
  // An excited-state run computes each molecule's own conformers, so a row holds two values that are not a pair and
  // the column that subtracts them is not a paired difference. One word means one thing, so the word changes.
  const member = l?.paired === false ? "conformer" : "pose";
  if (lineage.isError)
    return (
      <div className="banner" role="alert">
        This candidate&apos;s lineage could not be read: {lineage.error.message}
      </div>
    );
  if (!l) return <p className="empty-state">Reading what produced this number…</p>;
  return (
    <>
      <p className="panel-headline">
        <strong>{l.candidate}</strong>, {l.paired ? "paired ΔΔE" : `Δ ${l.quantity}`}{" "}
        <span className="num">
          {l.mean.toFixed(2)} ± {l.sem.toFixed(2)}
        </span>{" "}
        {l.unit}
      </p>
      <p className="lede">
        {l.paired
          ? `The mean over ${l.n} paired poses of ${l.candidate}'s ${l.quantity} minus ${l.parent}'s at the same pose. ± is the standard error of those ${l.n} differences.`
          : `${l.candidate}'s mean over its own conformers minus ${l.parent}'s over its own. The conformers of two molecules are not pairs, so no row below is a difference.`}
      </p>
      <p className="lede">
        <strong>Where this number is served from.</strong> The join above —{" "}
        this candidate&apos;s mean, its standard error, its pose pairs and the steps that ran — is what{" "}
        <span className="mono">GET /api/runs/{"{id}"}/lineage?candidate=</span> returns.{" "}
        <span className="mono">GET /api/runs/{"{id}"}/ddE</span> carries the same mean and standard error for every
        analogue with the floor, its source, z and keep beside them, and{" "}
        <span className="mono">GET /api/runs/{"{id}"}/per_pose</span> carries the per-pose values the mean is taken
        over.
      </p>

      <h3>{member === "pose" ? "Pose by pose" : "Conformer by conformer"}</h3>
      {perPose.isError ? (
        <p className="empty-state" data-testid="per-pose-absent">
          The per-pose values could not be read: {perPose.error.message}
        </p>
      ) : rows.length === 0 ? (
        <p className="empty-state">No per-pose row for {candidate} in this run.</p>
      ) : (
        <table className="grid" data-testid="panel-poses">
          <caption className="lede">
            {l.quantity} in {l.unit}. Pick a number in the last column to see the SCFs behind that {member}.
            {l.paired
              ? ""
              : " The two values in a row are each molecule's own conformer and are not a pair, so the last column subtracts two numbers that were computed independently."}
          </caption>
          <thead>
            <tr>
              <th className="num">{member === "pose" ? "Pose" : "Conformer"}, as this run numbers it</th>
              <th className="num">{l.paired ? "Pairing index" : "Recorded index"}</th>
              <th className="num">{candidate}</th>
              <th className="num">{l.parent}</th>
              <th className="num">{l.paired ? "Difference" : "The two subtracted"}</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.position}>
                <td className="num">{r.position}</td>
                <td className="num">{r.pose}</td>
                <td className="num">{r.value.toFixed(2)}</td>
                <td className="num">{r.parent_value.toFixed(2)}</td>
                <td className="num">
                  <button
                    type="button"
                    className="val"
                    aria-controls="trace-panel"
                    data-pose={r.position}
                    onClick={(e) => onPose(r.pose, r.position, e.currentTarget)}
                  >
                    {r.paired.toFixed(2)}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <p className="lede">
        <strong>Two numbering schemes, named.</strong> The first column is the {member}&apos;s place in this
        candidate&apos;s recorded {member}s, which is the number <span className="mono">GET /api/runs/{"{id}"}/calcs</span>{" "}
        and <span className="mono">GET /api/runs/{"{id}"}/scene</span> take, and the number the buttons pass. The
        second is the original index the record kept{l.paired ? ", which is what the pairing is done on" : ""}; the
        two differ only where failed SCFs dropped poses pairwise and{" "}
        <span className="mono">results.pose_index</span> was written. The index the docking stage built a pose under
        is not recorded as such, so no column here claims it.
      </p>

      <h3>The computation that produced them</h3>
      <dl className="kv">
        <div>
          <dt>Stage</dt>
          <dd>{measure ? measure.label : "the measuring stage is not in this record's funnel"}</dd>
        </div>
        <div>
          <dt>What it gave</dt>
          <dd>{measure?.gives.length ? measure.gives.join("; ") : "not named by the catalog for this stage"}</dd>
        </div>
        <div>
          <dt>Calc log</dt>
          <dd>
            {l.calcs === null ? (
              <span className="absent">not recorded for this run</span>
            ) : (
              <>
                <span className="mono">{l.calcs.file}</span>
                {l.calcs.n === null || l.calcs.n === undefined ? "" : `, ${l.calcs.n} lines`}
              </>
            )}
          </dd>
        </div>
        {l.field === null ? null : (
          <div>
            <dt>Pocket field</dt>
            <dd>
              {l.field.n_charges} point charges
              {l.field.provenance === null ? (
                <>
                  , provenance <span className="absent">not recorded for this run</span>
                </>
              ) : (
                `, ${Object.entries(l.field.provenance)
                  .map(([k, v]) => `${k} ${String(v)}`)
                  .join(", ")}`
              )}
            </dd>
          </div>
        )}
      </dl>

      <h3>Engine and build</h3>
      <dl className="kv" data-testid="panel-engine">
        <div>
          <dt>ferric</dt>
          <dd className="mono">
            {Object.keys(l.engine).length === 0 ? (
              <span className="absent">not recorded for this run</span>
            ) : (
              Object.entries(l.engine)
                .map(([k, v]) => `${k} ${String(v)}`)
                .join(", ")
            )}
          </dd>
        </div>
        <div>
          <dt>smeltery</dt>
          <dd className="mono">
            {l.smeltery === null ? (
              <span className="absent">not recorded for this run</span>
            ) : (
              Object.entries(l.smeltery)
                .map(([k, v]) => `${k} ${String(v)}`)
                .join(", ")
            )}
          </dd>
        </div>
        <div>
          <dt>Input digest</dt>
          <dd className="mono">{l.digest.slice(0, 12)}</dd>
        </div>
      </dl>
      <p className="lede">
        A build whose <span className="mono">provenance</span> does not begin VERIFIED, or whose{" "}
        <span className="mono">dirty</span> is true, is never served from the store and never written to it, because
        its commit does not say what was built. Both fields are above, as the record holds them.
      </p>

      <h3>Settings it ran under</h3>
      {step === undefined ? (
        <p className="lede">This record holds no measuring step, so there are no settings to show.</p>
      ) : step.settings === null ? (
        <p className="lede" data-testid="settings-missing">
          Not recorded. This stage should have a tier and the record holds none, which lineage names in{" "}
          <span className="mono">missing</span> rather than passing an empty table off as a stage with no knobs.
        </p>
      ) : (
        <Settings
          settings={Object.entries(step.settings).map(([name, value]) => ({ name, value }))}
          from={Object.keys(step.settings).length ? "tiers" : null}
        />
      )}

      <h3>Computed here or served from the store</h3>
      <ReuseScf runId={runId} />
      <Recompute />
      {l.missing.length ? (
        <p className="lede" data-testid="lineage-missing">
          This run recorded none of: {l.missing.join(", ")}.
        </p>
      ) : null}
    </>
  );
}

function PoseBody({
  runId,
  candidate,
  pose,
  position,
  onBackToCandidate,
}: {
  runId: string;
  candidate: string;
  pose: number;
  position: number;
  onBackToCandidate: () => void;
}) {
  const perPose = useQuery(perPoseQuery(runId));
  const lineage = useQuery(lineageQuery(runId, candidate));
  const row = (perPose.data ?? []).find((r) => r.candidate === candidate && r.position === position);
  const paired = lineage.data?.paired !== false;
  const member = paired ? "pose" : "conformer";
  return (
    <>
      <p className="panel-headline">
        <strong>
          {candidate}, {member} {position}
        </strong>{" "}
        ({paired ? "pairing" : "recorded"} index {pose})
        {row ? (
          <>
            , {paired ? "difference" : "the two subtracted"} <span className="num">{row.paired.toFixed(2)}</span>
          </>
        ) : null}
      </p>
      <p className="lede">
        {paired
          ? `One difference rests on both legs of this pose for ${candidate} and both legs of the parent's paired pose: the interaction energies are each a field leg minus a vacuum leg, and the two are subtracted. The parent's legs are shared with every other analogue's difference at this pose.`
          : `The log below is this conformer's own computation and nothing else. The parent's conformers were computed separately and are not paired with it, so the subtraction above is of two independent numbers.`}
      </p>
      <h3>The SCF log for this pose</h3>
      <p className="lede">
        Every line of <span className="mono">GET /api/runs/{"{id}"}/calcs?candidate=&amp;pose=</span>, as written,
        matched on the original pose index the API maps this pose to. Each line carries its own remedy rung: rung 0 is
        the tier&apos;s own settings, and rung k is rung 0 with remedy k applied after an SCF that did not converge, so
        an iteration count at rung 0 is told apart from the same count reached after a remedy.
      </p>
      <ScfLog runId={runId} candidate={candidate} position={position} summary />
      <p className="controls">
        <button type="button" onClick={onBackToCandidate}>
          Back to {candidate}&apos;s ΔΔE
        </button>
      </p>
    </>
  );
}

/**
 * Where the config this run read is, in the three states the route answers in.
 *
 * `GET /api/runs/{id}/config` returns the file's own text when it is beside the run, and `text: null` with a
 * `reason` when it is not -- either because the record names a file that has gone, or because the record names no
 * config at all. Those are two different facts and are said as two, because the first still identifies what ran.
 * Nothing is rebuilt from the record to stand in for the bytes: a rebuild drops the comments, which in this project
 * are the documentation, and a plausible config that is not the one that ran is worse than none.
 */
function StagedConfig({ cfg }: { cfg: Schemas["RunConfig"] | undefined }) {
  if (cfg === undefined) return <>Reading the staged config…</>;
  if (cfg.text !== null)
    return (
      <>
        <span className="mono">{cfg.file}</span>
        {cfg.sha256 ? (
          <>
            , sha256 <span className="mono">{cfg.sha256.slice(0, 12)}</span>
          </>
        ) : null}{" "}
        — the bytes this run read.
        {cfg.changed ? ` ${cfg.reason}: this is the current file, not provenance.` : ""}
      </>
    );
  if (cfg.file)
    return (
      <>
        <span className="mono">{cfg.file}</span>
        {cfg.sha256 ? (
          <>
            , sha256 <span className="mono">{cfg.sha256.slice(0, 12)}</span>
          </>
        ) : null}
        . Not kept beside the run: {cfg.reason}. The record names the file and its digest, so what ran can still be
        identified, but the bytes are gone from this directory. Nothing is rebuilt to stand in for them — a
        plausible config that is not the one that ran is worse than none.
      </>
    );
  return (
    <>
      <span className="absent">not recorded for this run</span>. {cfg.reason}, so the value above is all this record
      says about where the floor was set.
    </>
  );
}

function FloorBody({ runId }: { runId: string }) {
  const table = useQuery(ddeQuery(runId));
  const resolved = useQuery(resolvedQuery(runId));
  const cfg = useQuery(runConfigQuery(runId));
  const t = table.data;
  if (!t) return <p className="empty-state">Reading the floor…</p>;
  const measured: Measured[] = t.rows.map((r) => ({ candidate: r.candidate, mean: r.mean, sem: r.sem, n: r.n }));
  const all = pairsOf(measured, t.floor, t.z, resolved.data);
  const yes = all.filter((p) => p.resolved).length;
  const floorOnly = all.filter((p) => !p.resolved && p.overFloor).length;
  return (
    <>
      <p className="panel-headline">
        <strong>The floor</strong>,{" "}
        <span className="num">
          {t.floor} {t.unit}
        </span>
      </p>
      <p className="lede">
        A systematic error the standard error cannot see. A pair is resolved only when its difference exceeds the
        floor <em>and</em> exceeds z·√(SEM<sub>a</sub>² + SEM<sub>b</sub>²); both comparisons are strict, so a
        difference of exactly the floor is not resolved, and a candidate whose standard error is not a finite number
        is resolved from nothing at all, whatever its gap.
      </p>
      <h3>Where this value came from</h3>
      <dl className="kv">
        <div>
          <dt>Value</dt>
          <dd>
            <span className="num">{t.floor}</span> {t.unit}, from <span className="mono">inputs.floor.value</span>
          </dd>
        </div>
        <div>
          <dt>Source, as recorded</dt>
          <dd data-testid="floor-source">
            <span className="mono">&quot;{t.floor_source}&quot;</span> — <span className="mono">inputs.floor.source</span>
            , in full
          </dd>
        </div>
        <div>
          <dt>Set in</dt>
          <dd data-testid="floor-config">
            <StagedConfig cfg={cfg.data} />
          </dd>
        </div>
        <div>
          <dt>
            Kind <span className="lede">(not recorded)</span>
          </dt>
          <dd data-testid="floor-kind">
            An explicit <span className="mono">[cut] floor</span> carries no recorded kind.{" "}
            <span className="mono">cut()</span> takes a bare float for its floor, and{" "}
            <span className="mono">inputs.floor</span> holds a value and a source and nothing else, so nothing in this
            record says which error the number bounds. It is read here as bounding the error in a difference taken
            under one condition, because that is what the cut compares a pair&apos;s gap against.{" "}
            <span className="mono">smeltery.floor.Floor</span> is the type that would carry a recorded kind.
          </dd>
        </div>
      </dl>
      <h3>Which pairs it resolves</h3>
      {resolved.isError ? (
        <p className="empty-state">
          The resolved matrix could not be read: {resolved.error.message}. Without it this screen will not say which
          pairs the cut separated, because that is the cut&apos;s answer and not one to recompute here.
        </p>
      ) : (
        <p className="lede" data-testid="floor-summary">
          This floor, with z = {t.z}, resolves {yes} of the {all.length}{" "}
          {all.length === 1 ? "pair" : "pairs"} among the measured analogues and leaves {all.length - yes} unresolved.
          Of those {all.length - yes}, {floorOnly} clear the floor and fail only the z test. Raising the floor can
          only unresolve pairs; it can never resolve one.
        </p>
      )}
      <table className="grid" data-testid="floor-pairs">
        <caption className="lede">
          Every pair. The gap is the difference of the two means and the z-bound is z·√(SEM<sub>a</sub>² +
          SEM<sub>b</sub>²), both computed from the unrounded means and standard errors and shown to 2 dp. The
          verdict is <span className="mono">GET /api/runs/{"{id}"}/resolved</span>, which is the funnel&apos;s own
          predicate, so this screen never decides more than the cut did.
        </caption>
        <thead>
          <tr>
            <th>Pair</th>
            <th className="num">Gap</th>
            <th className="num">&gt; floor?</th>
            <th className="num">z-bound</th>
            <th className="num">&gt; z-bound?</th>
            <th>Resolved</th>
          </tr>
        </thead>
        <tbody>
          {all.map((p) => (
            <tr key={`${p.a}/${p.b}`}>
              <td>
                {p.a} / {p.b}
              </td>
              <td className="num">{p.gap.toFixed(2)}</td>
              <td className="num">{p.overFloor ? "yes" : "no"}</td>
              <td className="num">{p.noSem ? "—" : p.zBound.toFixed(2)}</td>
              <td className="num">{p.noSem ? "no standard error" : p.overZ ? "yes" : "no"}</td>
              <td>{p.resolved ? "resolved" : "not resolved"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </>
  );
}

/**
 * The panel itself: part of the screen, not an overlay over it.
 *
 * The heading is focused on every selection and is the one place a selection is named, so a reader working by
 * keyboard lands on a heading that tells them what they just opened rather than somewhere in a redrawn table.
 */
export function ProvenancePanel({
  runId,
  selected,
  stages,
  picks,
  onSelect,
  onBack,
}: {
  runId: string;
  selected: Selection;
  stages: readonly Stage[] | undefined;
  /** How many selections the reader has made. Focus follows a selection they made and never the one the page
   * opened with -- and the page's own default changes once the ΔΔE table arrives, which is not a selection
   * either. Taking focus from the top of a page nobody has clicked on is how a screen reader loses the heading
   * it was about to read. */
  picks: number;
  onSelect: (sel: Selection, el?: HTMLElement) => void;
  onBack: () => void;
}) {
  const head = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    if (picks === 0) return;
    head.current?.focus({ preventScroll: true });
  }, [picks]);
  return (
    <aside className="inspector trace-panel" id="trace-panel" aria-labelledby="trace-panel-title">
      <h2 id="trace-panel-title" tabIndex={-1} ref={head} data-testid="trace-panel-title">
        {headingFor(selected, stages)}
      </h2>
      {selected.kind === "candidate" ? (
        <CandidateBody
          runId={runId}
          candidate={selected.candidate}
          onPose={(pose, position, el) =>
            onSelect({ kind: "pose", candidate: selected.candidate, pose, position }, el)
          }
        />
      ) : null}
      {selected.kind === "pose" ? (
        <PoseBody
          runId={runId}
          candidate={selected.candidate}
          pose={selected.pose}
          position={selected.position}
          onBackToCandidate={() => onSelect({ kind: "candidate", candidate: selected.candidate })}
        />
      ) : null}
      {selected.kind === "stage" ? <StageBody runId={runId} stage={selected.stage} /> : null}
      {selected.kind === "floor" ? <FloorBody runId={runId} /> : null}
      <p className="controls">
        <button type="button" onClick={onBack} data-testid="trace-back">
          Back to what I clicked
        </button>
      </p>
    </aside>
  );
}
