import { useQuery } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { hasResult } from "../../api/client";
import {
  ddeQuery,
  lineageQuery,
  resolvedQuery,
  reuseQuery,
  stagesQuery,
  verdictQuery,
} from "../../api/queries";
import { groupLabel, groupSizes } from "../../components/cut";
import {
  LadderTime,
  StageLadder,
  secondsByStage,
} from "../../components/StageLadder";
import {
  ProvenancePanel,
  type Selection,
} from "../../components/ProvenancePanel";
import {
  pairVerdict,
  pairsOf,
  widestInGroup,
  type Measured,
} from "../../components/pairTests";
import { deltaLabel } from "../../components/quantity";
import { VerdictBanner } from "../../components/VerdictBanner";
import { useRunId } from "./RunLayout";

/**
 * Trace: the walk from a result down to the computation that produced it.
 *
 * This is a tab of its own rather than more of Summary. Summary is a flat read -- which run this is, what it was
 * asked, which stages ran, what came out -- and its job is that a reader of Results has been told the question
 * before the answer. Nothing on it is a control. This screen is the opposite: every number on it is a control, and
 * the page exists so that no number is a dead end. Folding the two together would have meant either making
 * Summary's four tables clickable, which changes the one screen that is deliberately a plain read, or putting the
 * provenance panel on a page with no numbers to open it from. So the two overlap in one place only: the ΔΔE table
 * is here as the way in to the poses and the SCFs, and the parent, the candidates and the cut's own terms stay on
 * Summary, which is linked from the top of this page rather than repeated on it.
 *
 * What this screen cannot state is marked as such wherever it appears, because a screen cannot be more honest than
 * the record behind it. Whether a stage was computed here or served is read at `GET /api/runs/{id}/reuse`, and a
 * run whose record carries no reuse block says so rather than being drawn as computed. The seconds come from the
 * funnel for a run recorded since they were carried through, and from the stage log for an older one. What is
 * still missing is any way to recompute one stage and compare.
 */
export function Trace() {
  const runId = useRunId();
  const [selected, setSelected] = useState<Selection | null>(null);
  const [picks, setPicks] = useState(0);
  const source = useRef<HTMLElement | null>(null);

  const verdict = useQuery(verdictQuery(runId));
  const ok = hasResult(verdict.data);
  const table = useQuery({ ...ddeQuery(runId), enabled: ok });
  const resolved = useQuery({ ...resolvedQuery(runId), enabled: ok });
  const ladder = useQuery({ ...stagesQuery(runId), enabled: ok });
  // One candidate, for one reason: `/lineage` is the only route that serves per-stage seconds. Which candidate is
  // immaterial -- the stage log is the run's, not a candidate's -- so the first row of the ΔΔE table is used and
  // the page says so beside the ladder rather than offering a choice that changes nothing.
  const forSeconds = table.data?.rows[0]?.candidate;
  // Which stages were served from the store, for the time table. Undefined where the record says nothing about
  // reuse, which is a different fact from none served, and the table says which of the two it is showing.
  const reuse = useQuery(reuseQuery(runId));
  const served = reuse.data?.present
    ? new Set(
        (
          (reuse.data.reuse?.stages as
            { stage: string; reused?: boolean | null }[] | undefined) ?? []
        )
          .filter((e) => e.reused)
          .map((e) => e.stage),
      )
    : undefined;
  const lineage = useQuery({
    ...lineageQuery(runId, forSeconds),
    enabled: forSeconds !== undefined,
  });

  const t = table.data;
  const stages = ladder.data?.stages;
  const sizes = groupSizes(t?.rows ?? []);
  const measured: Measured[] = (t?.rows ?? []).map((r) => ({
    candidate: r.candidate,
    mean: r.mean,
    sem: r.sem,
    n: r.n,
  }));
  const pairs = t ? pairsOf(measured, t.floor, t.z, resolved.data) : [];
  const seconds = secondsByStage(stages ?? [], lineage.data?.steps);
  const delta = deltaLabel(t?.quantity);

  const open = (sel: Selection, el?: HTMLElement) => {
    if (el) source.current = el;
    setSelected(sel);
    setPicks((n) => n + 1);
  };
  const back = () => {
    const el = source.current;
    if (el && document.contains(el)) {
      el.scrollIntoView({ block: "center" });
      el.focus({ preventScroll: true });
    }
  };
  const shown: Selection =
    selected ??
    (forSeconds
      ? { kind: "candidate", candidate: forSeconds }
      : { kind: "floor" });

  return (
    <div className="body">
      <main className="work" data-testid="run-trace">
        <h1>Trace</h1>
        <p className="lede">
          Every number here opens what produced it: from an analogue&apos;s{" "}
          {delta.toLowerCase()} to the poses behind it, from a pose to its SCFs,
          and from any stage to the settings, engine and build it ran under.
          What the run is and what it was asked are on Summary and are not
          repeated here.
        </p>

        <VerdictBanner runId={runId} />

        {!ok ? (
          <p className="empty-state" data-testid="trace-no-result">
            This run has no result to trace yet: the verdict above says what the
            record is missing. The stages, the ΔΔE table and the per-pose values
            are all refused for an INCOMPLETE record, so there is nothing here
            to open — which is a state of the record, not a failed read.
          </p>
        ) : null}

        {table.isError ? (
          <div className="banner" role="alert">
            The paired ΔΔE table could not be read: {table.error.message}
          </div>
        ) : null}

        {ok && t ? (
          <section aria-labelledby="came-h">
            <h2 id="came-h">What came out</h2>
            <p className="lede">
              {delta} against the parent, best first. A <strong>group</strong>{" "}
              is a set in which no member is separated from any other by both of
              the cut&apos;s tests, so inside a group there is no order. The
              floor is{" "}
              <button
                type="button"
                className="val"
                aria-controls="trace-panel"
                aria-current={shown.kind === "floor" ? "true" : undefined}
                data-testid="open-floor"
                onClick={(e) => open({ kind: "floor" }, e.currentTarget)}
              >
                {t.floor} {t.unit}
              </button>{" "}
              and z is {t.z}; the cut was asked to keep {t.keep}.
            </p>
            {t.rows.length === 0 ? (
              <p className="empty-state">
                No analogue has a {delta.toLowerCase()} in this run; the parent
                alone gives nothing to compare, so there is no number here to
                open.
              </p>
            ) : (
              <table className="grid" data-testid="trace-cut">
                <thead>
                  <tr>
                    <th>Analogue</th>
                    <th className="num">
                      {delta} ({t.unit})
                    </th>
                    <th className="num">Poses behind the mean</th>
                    <th>Group</th>
                    <th className="num">Widest gap in its group</th>
                    <th>Against the floor and against z</th>
                  </tr>
                </thead>
                <tbody>
                  {t.rows.map((r) => {
                    const members = measured.filter(
                      (m) =>
                        t.rows.find((x) => x.candidate === m.candidate)
                          ?.group === r.group,
                    );
                    const widest = widestInGroup(members, pairs);
                    const size = sizes.get(r.group) ?? 1;
                    const picked =
                      shown.kind === "candidate" &&
                      shown.candidate === r.candidate;
                    return (
                      <tr key={r.candidate} data-candidate={r.candidate}>
                        <td>{r.candidate}</td>
                        <td className="num">
                          <button
                            type="button"
                            className="val"
                            aria-controls="trace-panel"
                            aria-current={picked ? "true" : undefined}
                            onClick={(e) =>
                              open(
                                { kind: "candidate", candidate: r.candidate },
                                e.currentTarget,
                              )
                            }
                          >
                            {r.mean.toFixed(2)} ± {r.sem.toFixed(2)}
                          </button>
                        </td>
                        <td className="num">{r.n}</td>
                        <td>{groupLabel(r.group, size)}</td>
                        <td className="num">
                          {widest === null
                            ? "no pair in it"
                            : `${widest.gap.toFixed(2)} (${widest.a} to ${widest.b})`}
                        </td>
                        <td>
                          {widest === null
                            ? "a group of one: it is separated from a member of the group before it, which is not a claim that it is separated from everything else"
                            : pairVerdict(widest)}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            )}
            {resolved.isError ? (
              <p className="empty-state" data-testid="resolved-absent">
                Which pairs the cut separated could not be read:{" "}
                {resolved.error.message}. The two comparisons above are still
                shown, because they are arithmetic on the means and standard
                errors; the verdict beside them is the cut&apos;s own and is not
                recomputed here, so until that read succeeds every pair reads as
                not resolved.
              </p>
            ) : null}
          </section>
        ) : null}

        {ok ? (
          <section aria-labelledby="ran-h">
            <h2 id="ran-h">What ran</h2>
            <p className="lede">
              In the order it ran, with what each stage takes and gives in the
              catalog&apos;s own words, the seconds it is recorded as taking,
              and how many candidates it took and passed on. Pick a stage to see
              its settings, its engine and its build.
            </p>
            <p className="lede">
              <strong>Where the seconds come from.</strong> Two places, because
              older records keep them somewhere else. A run recorded today
              carries the time of every stage in{" "}
              <span className="mono">results.funnel</span>, which{" "}
              <span className="mono">GET /api/runs/{"{id}"}/stages</span>{" "}
              serves; it once copied four keys and dropped the time, so every
              row but the measurement read{" "}
              <span className="mono">seconds: null</span>. A run recorded before
              that fix carries them only in{" "}
              <span className="mono">results.stages</span>, the stage log, which{" "}
              <span className="mono">GET /api/runs/{"{id}"}/lineage</span>{" "}
              serves as <span className="mono">LineageStep.seconds</span>. This
              screen reads both and prefers the stage log, so an old run shows
              its figures too
              {forSeconds
                ? ` (read for ${forSeconds}, whose lineage carries the run's own stage log)`
                : ""}
              . The stage log holds no row for the parity gate or the cut, so
              for those two the funnel is the only source. Rows with no seconds
              are not recorded, which is not nought.
            </p>
            {lineage.isError ? (
              <p className="empty-state" data-testid="trace-no-seconds">
                The per-stage seconds could not be read: {lineage.error.message}
                . Every row below therefore reads &ldquo;seconds not
                recorded&rdquo;, which here means this screen could not read
                them and not that the run never timed the stage — the stage log
                may well hold a figure for it.
              </p>
            ) : null}
            <p className="lede">
              <strong>
                Computed here or served from the store is not readable.
              </strong>{" "}
              The record carries it —{" "}
              <span className="mono">results.reuse</span> holds, per stage, its
              key, its upstream and output digests, whether it can be served and
              whether it was, and beside those an{" "}
              <span className="mono">scf</span> block counting the SCF legs
              computed, stored and reused — and Bench serves no route for any of
              it. So the one question this ladder exists to answer cannot be
              asked of the API, and every row below says so rather than
              guessing.
            </p>
            <p className="controls">
              <button
                type="button"
                onClick={() => {
                  const h = document.getElementById("trace-panel-title");
                  h?.scrollIntoView({ block: "start" });
                  h?.focus({ preventScroll: true });
                }}
              >
                Skip to the panel
              </button>
              <span className="lede">
                Moves focus to the panel that a stage or a number opens.
              </span>
            </p>
            {ladder.isError ? (
              <div className="banner" role="alert">
                The stages could not be read: {ladder.error.message}
              </div>
            ) : ladder.isPending ? (
              <p className="empty-state">Reading the stages…</p>
            ) : stages && stages.length === 0 ? (
              <p className="empty-state" data-testid="trace-no-funnel">
                This record has no funnel.{" "}
                <span className="mono">results.funnel</span> is absent, so there
                is no list of stages to show: not one stage, not nought stages —
                no list. A record written before the funnel existed is read this
                way, and it is a record that ran its stages without writing them
                down rather than a run that executed nothing. Nothing can be
                asked for: the stages were never recorded and cannot be
                recovered from this directory. What came out, above, is intact.
              </p>
            ) : stages ? (
              <>
                <StageLadder
                  served={served}
                  stages={stages}
                  seconds={seconds}
                  selected={shown.kind === "stage" ? shown.stage : null}
                  onPick={(stage, el) => open({ kind: "stage", stage }, el)}
                />
                <h3>How long it took</h3>
                <LadderTime stages={stages} seconds={seconds} served={served} />
              </>
            ) : null}
          </section>
        ) : null}
      </main>
      {/* No panel for a record with no result: every body behind it reads a route that is refused for an
          INCOMPLETE record, so offering one would be offering a 409 four ways. */}
      {ok ? (
        <ProvenancePanel
          runId={runId}
          selected={shown}
          stages={stages}
          picks={picks}
          onSelect={open}
          onBack={back}
        />
      ) : null}
    </div>
  );
}
