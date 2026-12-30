import { useQuery } from "@tanstack/react-query";
import { Link, useParams } from "react-router-dom";

import { api, unwrap } from "../api/client";

/** What a workflow calls itself, in words a reader of this page would use. */
const KINDS: Record<string, string> = {
  benchmark: "Benchmark: a method against a reference set",
  refine: "Ladder: geometries optimized by one method after another",
  reaction: "Reaction path: a transition state, and what a catalyst does to the barrier",
};

/** One benchmark, ladder or reaction-path run: what it answered, and the workflow's own table.
 *
 * The table is rendered by the workflow that wrote the run, not by this page, and shown as it comes. Three
 * workflows lay their results out three ways with nothing in common beyond being tables, so drawing each here
 * would be three layouts for this page to keep in step with three modules. Showing `format_results` means the
 * app and `smeltery run` cannot disagree about what a run answered.
 */
export function WorkflowRun() {
  const { runId = "" } = useParams();
  const doc = useQuery({
    queryKey: ["workflow-run", runId],
    queryFn: () => unwrap(api.GET("/api/workflow-runs/{run_id}", { params: { path: { run_id: runId } } })),
  });

  if (doc.isPending) return <p className="empty-state">Reading the run…</p>;
  if (doc.isError)
    return (
      <div className="banner" role="alert">
        This run could not be read: {String(doc.error.message)}
      </div>
    );

  const d = doc.data;
  const calcs = d.calculations as { total?: number; reused?: number; failed?: number } | undefined;
  return (
    <main className="page">
      <p className="lede">
        <Link to="/bench">Back to Bench</Link>
      </p>
      <h2>{d.campaign ?? d.workflow}</h2>
      <p className="lede">{KINDS[d.workflow] ?? `A ${d.workflow} run`}</p>

      {/* The answer first, because it is the run: everything below is the working behind it. */}
      {d.answer ? (
        <p className="verdict-line" data-testid="workflow-answer">
          {d.answer}
        </p>
      ) : (
        <p className="empty-state">This run recorded no answer.</p>
      )}

      <dl className="facts">
        {calcs?.total !== undefined ? (
          <>
            <dt>Calculations</dt>
            <dd data-testid="workflow-calcs">
              {calcs.total} run{calcs.reused ? `, ${calcs.reused} served from the store` : ""}
              {calcs.failed ? `, ${calcs.failed} failed` : ""}
            </dd>
          </>
        ) : null}
        {d.seconds != null ? (
          <>
            <dt>Took</dt>
            <dd>{Math.round(d.seconds)} s</dd>
          </>
        ) : null}
        {d.digest ? (
          <>
            <dt>Digest</dt>
            <dd className="mono">{d.digest.slice(0, 12)}</dd>
          </>
        ) : null}
      </dl>

      {d.table ? (
        <pre className="config-diff" data-testid="workflow-table">
          {d.table}
        </pre>
      ) : (
        <div className="banner" role="alert">
          {d.table_error ?? "This run's table could not be laid out."}
        </div>
      )}

      {(d.files ?? []).length > 0 ? (
        <section aria-label="Files this run wrote">
          <h3>Files it wrote</h3>
          <ul>
            {(d.files ?? []).map((f) => (
              <li key={f} className="mono">
                {f}
              </li>
            ))}
          </ul>
        </section>
      ) : null}
    </main>
  );
}
