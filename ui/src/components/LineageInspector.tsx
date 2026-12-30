import { useQuery } from "@tanstack/react-query";
import { type Schemas } from "../api/client";
import { lineageQuery } from "../api/queries";
import { Writable } from "./ReadOnly";
import { useOpenRunPipeline } from "./workspace/openFromRun";
import { deltaLabel } from "./quantity";
import { stamp } from "./time";

type Lineage = Schemas["Lineage"];
const ABSENT = "not recorded for this run";

function Absent() {
  return <span className="absent">{ABSENT}</span>;
}

const fixed = (v: number | null) => (v === null ? "—" : v.toFixed(2));

function fmtSeconds(s: number | null): string {
  return s === null ? "not timed" : `${s.toFixed(1)} s`;
}

function settingsText(settings: Record<string, unknown>): string {
  return Object.entries(settings)
    .map(([k, v]) => `${k} ${typeof v === "string" ? v : JSON.stringify(v)}`)
    .join(", ");
}

function MadeBy({ l }: { l: Lineage }) {
  const miss = (key: string) => l.missing.includes(key);
  return (
    <section aria-labelledby="made-by-h">
      <h3 id="made-by-h">Made by</h3>
      <table className="grid" aria-label="Made by">
        <tbody>
          {l.steps.map((s) => (
            <tr key={s.stage} data-testid="made-step">
              <td>{s.stage}</td>
              <td>
                {s.settings === null ? <Absent /> : Object.keys(s.settings).length === 0 ? "no settings" : settingsText(s.settings)}
                {`, ${fmtSeconds(s.seconds)}`}
              </td>
            </tr>
          ))}
          {/* An excited-state run has no pocket: a "0 charges" row would read as a field that failed to load. */}
          {l.field === null ? null : (
            <tr data-testid="made-field">
              <td>Field</td>
              <td>
                {l.field.n_charges} charges
                {l.field.provenance === null || miss("field.provenance") ? (
                  <>
                    , provenance <Absent />
                  </>
                ) : (
                  `, ${settingsText(l.field.provenance)}`
                )}
              </td>
            </tr>
          )}
          <tr data-testid="made-engine">
            <td>Engine</td>
            <td>{Object.keys(l.engine).length === 0 ? <Absent /> : settingsText(l.engine)}</td>
          </tr>
          <tr data-testid="made-smeltery">
            <td>smeltery</td>
            <td>{l.smeltery === null ? <Absent /> : settingsText(l.smeltery)}</td>
          </tr>
          <tr data-testid="made-digest">
            <td>Digest</td>
            <td className="mono" title={l.digest}>
              {l.digest.slice(0, 12)}
            </td>
          </tr>
          <tr data-testid="made-config">
            <td>Config file</td>
            <td>{l.config === null ? <Absent /> : `${l.config.file} (sha256 ${l.config.sha256.slice(0, 12)})`}</td>
          </tr>
          <tr data-testid="made-calcs">
            <td>Calculations</td>
            <td>{l.calcs === null ? <Absent /> : `${l.calcs.file}${l.calcs.n != null ? `, ${l.calcs.n} calculations` : ""}`}</td>
          </tr>
          <tr data-testid="made-ran">
            <td>Ran at</td>
            <td>{l.started_utc ? stamp(l.started_utc) : <Absent />}</td>
          </tr>
        </tbody>
      </table>
    </section>
  );
}

/** What made one candidate's ΔΔE (or its band's distance from the target): its values, then the steps behind them. */
export function LineageInspector({ runId, candidate, onClose }: { runId: string; candidate: string; onClose: () => void }) {
  // The same key and the same request as before, now through the shared query: the route's body is a union since
  // it answers without a candidate too, and `lineageQuery` narrows it to the half a named candidate is served.
  const q = useQuery(lineageQuery(runId, candidate));
  const l = q.data;
  const open = useOpenRunPipeline(runId);
  return (
    <aside className="inspector" aria-label="Lineage">
      <h2 style={{ marginTop: 0 }}>{candidate}</h2>
      {q.isError ? <p className="field-error">{q.error.message}</p> : null}
      {l ? (
        <>
          {l.paired ? (
            <p className="lede">
              Paired {l.quantity} = {l.mean.toFixed(2)} ± {l.sem.toFixed(2)}: the mean over {l.n} paired poses of {candidate}'s
              value minus {l.parent}'s in the same pose.
            </p>
          ) : (
            <p className="lede">
              {deltaLabel(l.quantity)} = {l.mean.toFixed(2)}
              {l.sem > 0 ? ` ± ${l.sem.toFixed(2)}` : ""} {l.unit}: {candidate}'s mean over its conformers minus {l.parent}'s
              over its own. The conformers of two molecules are not pairs.
            </p>
          )}
          <table className="grid" aria-label={l.paired ? "Per-pose values" : "Per-conformer values"}>
            <thead>
              <tr>
                <th className="num">{l.paired ? "Pose" : "Conformer"}</th>
                <th className="num">{candidate}</th>
                <th className="num">{l.parent}</th>
                {l.paired ? <th className="num">Difference</th> : null}
              </tr>
            </thead>
            <tbody>
              {l.poses.map((p) => (
                <tr key={p.pose}>
                  <td className="num">{p.pose}</td>
                  <td className="num">{fixed(p.value)}</td>
                  <td className="num">{fixed(p.parent_value)}</td>
                  {l.paired ? <td className="num">{fixed(p.difference)}</td> : null}
                </tr>
              ))}
            </tbody>
          </table>
          <MadeBy l={l} />
          {/*
           * Both buttons open the workspace on this run's pipeline, which creates it when it does not exist yet
           * (`POST /api/pipelines`). A read-only Bench refuses that, so offering them there is offering a 403 --
           * the same reason the shell hides its "Open the pipeline". The guard wraps the whole `.controls` row and
           * the mutation's error line, not each button: an empty `.controls` is still a flex row with margins, and
           * an error can only come from a click that is now impossible. Everything above stays -- the per-pose
           * table and Made by are reads, and lineage is exactly what a read-only Bench is for.
           */}
          <Writable>
            <p className="controls">
              <button type="button" disabled={open.isPending} onClick={() => open.mutate({})}>
                Open the pipeline that made this
              </button>
              <button type="button" disabled={open.isPending} onClick={() => open.mutate({ step: "measure" })}>
                Change a setting and re-run
              </button>
            </p>
            {open.isError ? <p className="field-error">{open.error.message}</p> : null}
          </Writable>
        </>
      ) : null}
      <button type="button" onClick={onClose}>
        Close
      </button>
    </aside>
  );
}
