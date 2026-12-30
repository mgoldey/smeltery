import { useQuery } from "@tanstack/react-query";
import { Suspense } from "react";
import { NavLink, Outlet, useParams } from "react-router-dom";
import { useCapabilities } from "../../api/capabilities";
import { Shell } from "../../components/Shell";
import { commentsQuery, proposalsQuery, useRunDigest } from "../../api/queries";

/**
 * The Run area's tabs: views OF this run, in the order you read them.
 *
 * Summary is first and is where `/run/:id` lands: it says which run this is, what it was asked, which stages ran
 * and what came out, so Results is read as an answer to a question the reader has already been told.
 *
 * Trace is the one tab whose numbers are controls: it walks from an analogue's ΔΔE to the poses behind it, to one
 * pose's SCFs, and from any stage to the settings, engine and build it ran under. It sits after Results because a
 * reader asks how a number was made after they have read it, not before.
 *
 * Two former tabs are deliberately absent. "Pipeline" was not a view -- it rendered "Opening the pipeline that made
 * this run…" and navigated away, so a tab click landed in a different area with different nav state; it is a button
 * in the context bar instead, which is what it always was. "Structure" never referenced the run at all (no `runId`),
 * so nesting it under `/run/:runId` misstated its scope; it is a top-level inspector now.
 */
export const RUN_TABS: { to: string; label: string }[] = [
  { to: "summary", label: "Summary" },
  { to: "results", label: "Results" },
  { to: "trace", label: "Trace" },
  { to: "poses", label: "Poses" },
  { to: "decisions", label: "Decisions" },
  { to: "proposals", label: "Proposals" },
  { to: "provenance", label: "Provenance" },
];

/** Tabs whose page only writes (or reads through a POST): not offered when the server is read-only. */
const WRITE_TABS = new Set(["decisions"]);

/** The run this page is about: the stable id from the URL (`/run/:runId`). An old all-digits link is passed through
 * unchanged -- the API still resolves it positionally and says so with a Deprecation header. */
export function useRunId(): string {
  const { runId } = useParams();
  if (!runId) throw new Error("no run in the URL");
  return runId;
}

/**
 * How much of someone else's input is waiting on the Proposals tab.
 *
 * Both halves of the chemist/colleague conversation happen on the Report page, which the chemist does not visit,
 * and the Proposals tab used to look identical whether a colleague had written five proposals or none. The counts
 * come from the same two queries the Proposals page itself runs -- `["runs"]` is already loaded by the context bar
 * on every run page, and react-query shares the other two -- so naming the number here costs the tab nothing that
 * opening it would not have cost anyway.
 *
 * Nothing is reported while either read is in flight or has failed: a tab that says "0" because a fetch broke
 * would be a worse signal than a tab that says nothing.
 *
 * Comments count while they are unread, which each one now says of itself (`POST /runs/{id}/comments/read` moves
 * the mark). Counting every comment made the badge say five were waiting when five had been read and answered.
 */
function useWaiting(runId: string | undefined): number | undefined {
  const { digest } = useRunDigest(runId);
  const proposals = useQuery({ ...proposalsQuery(digest), enabled: digest !== undefined });
  const comments = useQuery({ ...commentsQuery(runId), enabled: runId !== undefined });
  if (proposals.data === undefined || comments.data === undefined) return undefined;
  // Unread comments, not every comment: a badge that kept counting notes you had already read would be telling
  // you something waits when nothing does, and a signal that is wrong once is not read again.
  return proposals.data.length + comments.data.filter((c) => !c.read).length;
}

export function RunLayout() {
  const { runId } = useParams();
  const { readOnly } = useCapabilities();
  const waiting = useWaiting(runId);
  const tabs = (
    <nav className="tabs" aria-label="Run views">
      {RUN_TABS.filter((t) => !(readOnly && WRITE_TABS.has(t.to))).map((t) => {
        const n = t.to === "proposals" && waiting ? waiting : undefined;
        return (
          <NavLink
            key={t.to}
            to={`/run/${runId}/${t.to}`}
            aria-label={n ? `${t.label}, ${n} waiting` : undefined}
          >
            {t.label}
            {n ? (
              <>
                {" "}
                <span className="num" data-testid="proposals-waiting">
                  {n}
                </span>
              </>
            ) : null}
          </NavLink>
        );
      })}
    </nav>
  );
  return (
    <Shell tabs={tabs}>
      <Suspense fallback={<p className="lede">Loading the view.</p>}>
        <Outlet />
      </Suspense>
    </Shell>
  );
}
