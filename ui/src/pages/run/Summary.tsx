import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { hasResult, type Schemas } from "../../api/client";
import { ddeQuery, runQuery, stagesQuery, verdictQuery } from "../../api/queries";
import { cutOutcome, groupLabel, groupSizes } from "../../components/cut";
import { deltaLabel } from "../../components/quantity";
import { outName } from "../../components/runIdentity";
import { VerdictBanner } from "../../components/VerdictBanner";
import { useRunId } from "./RunLayout";

type Stage = Schemas["RunStages"]["stages"][number];

/**
 * What this run is, what it was asked, which stages ran, and what came out: the page someone lands on.
 *
 * Opening a run used to land on Results, which is the ΔΔE table and its figures -- an answer to a question the
 * reader has not been told. Everything here was already served and already recorded; what was missing was a screen
 * that put the four facts together, so the record's own `funnel` (which stages ran, taking how many candidates to
 * how many) sat beside `tiers[]` (the settings each one ran under) and neither was ever drawn.
 *
 * The verdict comes before the detail on purpose, in the app's one wording for it, so "does not resolve" is read as
 * the result it is. The numbers are not repeated here: the top of the cut is enough to know what happened, and
 * Results holds the table, the forest and the pairwise matrix.
 */
export function Summary() {
  const runId = useRunId();
  const detail = useQuery(runQuery(runId));
  const verdict = useQuery(verdictQuery(runId));
  const ladder = useQuery(stagesQuery(runId));
  const table = useQuery({ ...ddeQuery(runId), enabled: hasResult(verdict.data) });
  const d = detail.data;
  const sizes = groupSizes(table.data?.rows ?? []);
  const measured = ladder.data?.stages.find((s) => s.kind === "measure");

  return (
    <div className="body">
      <main className="work" data-testid="run-summary">
        <h1>{d ? d.campaign : "This run"}</h1>
        {detail.isError ? (
          <div className="banner" role="alert">
            This run cannot be read: {detail.error.message}
          </div>
        ) : null}
        {d ? (
          <p className="lede" data-testid="summary-lede">
            {d.analogues.length} {d.analogues.length === 1 ? "analogue" : "analogues"} of{" "}
            <strong>{d.parent}</strong>, ranked by {deltaLabel(d.quantity).toLowerCase()} in {d.unit}. Run directory{" "}
            <span className="mono">{outName(d.path) || d.path}</span>, input digest{" "}
            <span className="mono">{d.digest.slice(0, 12)}</span>.
          </p>
        ) : null}

        <VerdictBanner runId={runId} />

        {d ? (
          <section aria-labelledby="asked-h">
            <h2 id="asked-h">What it was asked</h2>
            <table className="grid" data-testid="summary-asked">
              <tbody>
                <tr>
                  <th scope="row">Parent</th>
                  <td>
                    {d.parent} <span className="mono">{d.candidates[d.parent]}</span>
                  </td>
                </tr>
                <tr>
                  <th scope="row">Candidates</th>
                  <td>
                    {Object.keys(d.candidates).length}, the parent included
                    {d.decisions_in?.excluded.length
                      ? `, after ${d.decisions_in.excluded.length} rejected in the previous round`
                      : ""}
                  </td>
                </tr>
                <tr>
                  <th scope="row">Ranked on</th>
                  <td>
                    <span className="mono">{d.quantity}</span> in {d.unit}
                    {measured ? `, from ${measured.label}` : ""}
                  </td>
                </tr>
                <tr>
                  <th scope="row">Cut</th>
                  <td>
                    keep {d.keep} at z = {d.z}
                  </td>
                </tr>
                <tr>
                  <th scope="row">Floor</th>
                  <td>
                    <span className="num">{d.floor}</span> {d.unit} ({d.floor_source})
                  </td>
                </tr>
              </tbody>
            </table>
          </section>
        ) : null}

        <section aria-labelledby="ran-h">
          <h2 id="ran-h">What ran</h2>
          <p className="lede">
            The stages this run executed, in order, with the settings each one ran under. A tier reports the settings
            it actually used, which can be more specific than the config asked for.
          </p>
          {ladder.isError ? (
            <div className="banner" role="alert">
              The stages could not be read: {ladder.error.message}
            </div>
          ) : ladder.isPending ? (
            <p className="empty-state">Reading the stages…</p>
          ) : ladder.data && ladder.data.stages.length === 0 ? (
            <p className="empty-state">
              This record holds no stage log, so what ran cannot be shown. It was written before the funnel was
              recorded.
            </p>
          ) : (
            <table className="grid" data-testid="summary-stages">
              <thead>
                <tr>
                  <th>Stage</th>
                  <th>Candidates</th>
                  <th>Settings it ran under</th>
                </tr>
              </thead>
              <tbody>
                {(ladder.data?.stages ?? []).map((s) => (
                  <tr key={s.stage} data-stage={s.stage}>
                    <td>
                      {s.label}
                      <div className="lede">
                        <span className="mono">{s.stage}</span>
                        {s.kind === "measure" ? ` · produced ${ladder.data?.quantity}` : ` · ${s.kind}`}
                        {s.seconds === null ? "" : ` · ${s.seconds.toFixed(1)} s`}
                      </div>
                    </td>
                    <td>{candidates(s)}</td>
                    <td>{settings(s)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </section>

        {hasResult(verdict.data) && table.data ? (
          <section aria-labelledby="came-h">
            <h2 id="came-h">What came out</h2>
            <table className="grid" data-testid="summary-cut">
              <thead>
                <tr>
                  <th>Candidate</th>
                  <th className="num">
                    {deltaLabel(table.data.quantity)} ({table.data.unit})
                  </th>
                  <th>Group</th>
                  <th>Outcome</th>
                </tr>
              </thead>
              <tbody>
                {table.data.rows.map((r) => (
                  <tr key={r.candidate}>
                    <td>{r.candidate}</td>
                    <td className="num">
                      {r.mean.toFixed(2)} ± {r.sem.toFixed(2)}
                    </td>
                    <td>{groupLabel(r.group, sizes.get(r.group) ?? 1)}</td>
                    <td>{cutOutcome(r.survivor)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <p className="next-step">
              <Link className="button" to={`/run/${runId}/results`}>
                Open the full result
              </Link>{" "}
              <span className="lede">The per-pose values, the forest plot and which pairs the floor resolves.</span>
            </p>
          </section>
        ) : null}
      </main>
    </div>
  );
}

/** What a stage did to the candidate list, in the funnel's own terms. An unranked cut passed nobody on, which is
 * not the same as passing zero candidates on, so it is said in words rather than as "0". */
function candidates(s: Stage): string {
  if (s.unranked) return `${s.candidates_in ?? "?"} in, none ranked`;
  if (s.candidates_in === null && s.candidates_out === null) return "—";
  if (s.candidates_in === s.candidates_out) return `${s.candidates_in} through`;
  return `${s.candidates_in ?? "?"} → ${s.candidates_out ?? "?"}`;
}

/** A stage's recorded knobs, or a statement that it records none. "Nothing recorded" is a different fact from an
 * empty table, and a reader deciding whether to trust a number needs to be able to tell them apart. */
function settings(s: Stage) {
  if (!s.settings.length) {
    return (
      <span className="lede">
        {s.settings_from === null ? "no settings of its own" : "nothing recorded"}
      </span>
    );
  }
  return (
    <ul className="stage-settings">
      {s.settings.map((p) => (
        <li key={p.name}>
          <span className="mono">{p.name}</span> = <span className="mono">{String(p.value)}</span>
        </li>
      ))}
    </ul>
  );
}
