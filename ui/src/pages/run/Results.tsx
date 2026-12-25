import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { hasResult } from "../../api/client";
import { cutOutcome, groupLabel, groupSizes } from "../../components/cut";
import { LineageInspector } from "../../components/LineageInspector";
import { EmptyState } from "../../components/EmptyState";
import { PerPoseTable } from "../../components/PerPoseTable";
import { PlotlyFigure } from "../../components/PlotlyFigure";
import { VerdictBanner } from "../../components/VerdictBanner";
import { deltaLabel } from "../../components/quantity";
import { useScheme } from "../../styles/scheme";
import { useRunId } from "./RunLayout";
import { Attrition } from "../../components/Attrition";
import { CalibrationPanel } from "../../components/CalibrationPanel";
import { SpectrumPanel } from "../../components/SpectrumPanel";
import { attritionQuery, ddeQuery, figureQuery, perPoseQuery, runQuery, verdictQuery } from "../../api/queries";

function useFigure(runId: string, name: "forest" | "matrix" | "per_pose" | "per_pose_values", enabled: boolean) {
  const theme = useScheme();
  return useQuery({ ...figureQuery(runId, name, theme), enabled });
}

export function Results() {
  const runId = useRunId();
  const [traced, setTraced] = useState<string | null>(null);
  const [pairs, setPairs] = useState(true);
  const verdict = useQuery(verdictQuery(runId));
  const ok = hasResult(verdict.data);
  const table = useQuery({ ...ddeQuery(runId), enabled: ok });
  const forest = useFigure(runId, "forest", ok);
  const matrix = useFigure(runId, "matrix", ok);
  const perPose = useFigure(runId, "per_pose", ok);
  const perPoseValues = useFigure(runId, "per_pose_values", ok && !pairs);
  const rows = useQuery({ ...perPoseQuery(runId), enabled: ok });
  const attrition = useQuery({ ...attritionQuery(runId), enabled: ok });
  const detail = useQuery({ ...runQuery(runId), enabled: ok });
  const sizes = groupSizes(table.data?.rows ?? []);
  const delta = deltaLabel(table.data?.quantity);
  // an absorption screen computes conformers of each molecule on its own; every other run docks poses in a site
  const member = detail.data?.makes_poses === false ? "conformer" : "pose";

  return (
    <div className="body">
      <main className="work">
        <VerdictBanner runId={runId} />
        {/* An absorption screen is read as spectra first; its ranking, the same views every run has, sits under them. */}
        {detail.data?.has_spectra ? <SpectrumPanel runId={runId} /> : null}
        {/* A failed ΔΔE read used to leave the verdict banner over empty space, which reads as "this run has no
            analogues" rather than "the table could not be fetched". The two are different facts. */}
        {table.isError ? (
          <div className="banner" role="alert">
            The paired ΔΔE table could not be read: {table.error.message}. The verdict above still holds; reload to
            try again.
          </div>
        ) : null}
        {ok && table.isPending ? <p className="empty-state">Reading the paired ΔΔE table…</p> : null}
        {ok && table.data ? (
          <>
            {attrition.isError ? <p className="empty-state">The attrition could not be read: {attrition.error.message}</p> : null}
            <Attrition data={attrition.data} />
            <CalibrationPanel data={detail.data?.calibration} />
            <h2>{delta} against the parent</h2>
            {/* One measurement per candidate (an excited-state screen: one optimised geometry each) has no spread of
                its own, so a "SEM 0.00" would read as perfect certainty. But such a run can still carry a finite SEM:
                the unpaired spread, recorded per candidate, which `funnel.resolved` tests like any other (it tests
                whether the SEM is finite, not how many measurements are behind it). So which sentence is true here
                depends on whether a spread was recorded, not on `n`. A spread is a POSITIVE finite SEM: zero is
                what a single geometry with nothing else to compare against records, and is the no-spread case. */}
            {table.data.rows.length && table.data.rows.every((r) => r.n <= 1 && !(Number.isFinite(r.sem) && r.sem > 0)) ? (
              <p className="lede" data-testid="single-measurement">
                One measurement per candidate and no spread recorded, so the uncertainty is the cut&apos;s floor
                (above), the error this method was measured to make. Candidates within the floor of each other share a
                group; their order inside it means nothing.
              </p>
            ) : table.data.rows.length && table.data.rows.every((r) => r.n <= 1) ? (
              <p className="lede" data-testid="single-measurement-unpaired">
                One measurement per candidate, so the ± here is not a spread over repeats of that candidate: it is the
                unpaired spread this run recorded. The cut tested it as well as the floor (above). Candidates it could
                not separate share a band and a label; their order inside it means nothing.
              </p>
            ) : (
              <p className="lede">
                Mean ± {table.data.z}·SEM per analogue. Candidates the cut could not separate share a band and a label;
                their order inside it means nothing.
              </p>
            )}
            {table.data.rows.length === 0 ? (
              <EmptyState action={{ label: "Open the run provenance", to: `/run/${runId}/provenance` }}>
                No analogue has a {delta} in this run; the parent alone gives nothing to compare.
              </EmptyState>
            ) : null}
            {forest.isError ? <p className="empty-state">The forest plot could not be drawn: {forest.error.message}</p> : null}
            {forest.data && table.data.rows.length ? <PlotlyFigure figure={forest.data} name="forest" /> : null}
            {table.data.rows.length ? (
              <table className="grid" aria-label={delta}>
                <thead>
                  <tr>
                    <th>Candidate</th>
                    <th className="num">Mean ({table.data.unit})</th>
                    <th className="num">SEM</th>
                    <th className="num">Interval</th>
                    <th className="num">{member === "conformer" ? "Conformers" : "Poses"}</th>
                    <th>Group</th>
                    <th>Cut</th>
                  </tr>
                </thead>
                <tbody>
                  {table.data.rows.map((r) => (
                    <tr key={r.candidate}>
                      <td>
                        <button
                          type="button"
                          className="link"
                          aria-label={`Trace ${r.candidate}`}
                          aria-pressed={traced === r.candidate}
                          onClick={() => setTraced(r.candidate)}
                        >
                          {r.candidate}
                        </button>
                      </td>
                      <td className="num">{r.mean.toFixed(2)}</td>
                      <td className="num">{r.n <= 1 ? "—" : r.sem.toFixed(2)}</td>
                      <td className="num">
                        {r.n <= 1 ? "—" : `${r.lo.toFixed(2)} to ${r.hi.toFixed(2)}`}
                      </td>
                      <td className="num">{r.n}</td>
                      <td>{groupLabel(r.group, sizes.get(r.group) ?? 1)}</td>
                      <td>{cutOutcome(r.survivor)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : null}
            {/* The verdict is a reading, not a decision. This is the one step the app exists to support, and until
                now it was a tab you had to know to click. */}
            {table.data.rows.length ? (
              <p className="next-step">
                <Link className="button primary" to={`/run/${runId}/decisions`} data-testid="go-decide">
                  Decide on these candidates
                </Link>{" "}
                <span className="lede">
                  Keep, reject or hold each one with a reason, then carry those decisions into the next round.
                </span>
              </p>
            ) : null}
            {table.data.rows.length ? (
              // Deciding is the primary move off this page; comparing is a side road, so it is a quiet link and
              // not a second button competing with it. Compare had no way in from a run at all before this.
              <p className="lede" data-testid="go-compare-line">
                Ran this series another way?{" "}
                <Link to={`/compare?a=${encodeURIComponent(runId)}`} data-testid="go-compare">
                  Compare this run with another
                </Link>
                .
              </p>
            ) : null}
            <h2>Can these two be told apart?</h2>
            <p className="lede">The funnel's own test for each pair, at the same z and floor as the cut.</p>
            {matrix.isError ? <p className="empty-state">The pair matrix could not be drawn: {matrix.error.message}</p> : null}
            {matrix.data && table.data.rows.length ? <PlotlyFigure figure={matrix.data} name="matrix" /> : null}
            <h2>Per-{member} pairs</h2>
            <div className="controls" role="group" aria-label="Per-pose view">
              <button type="button" aria-pressed={pairs} onClick={() => setPairs(true)}>
                Paired lines
              </button>
              <button type="button" aria-pressed={!pairs} onClick={() => setPairs(false)}>
                Values per {member}
              </button>
            </div>
            {pairs ? (
              <>
                <p className="lede">
                  {member === "conformer"
                    ? "Each line joins the parent's band to an analogue's band, conformer by conformer. Conformers are computed on their own, not built on the parent's, so nothing is cancelled by pairing them."
                    : "Each line joins an analogue's pose to the parent's pose with the same index; pairing is why the paired SEM is small."}
                </p>
                {perPose.isError ? <p className="empty-state">{perPose.error.message}</p> : null}
                {perPose.data && table.data.rows.length ? <PlotlyFigure figure={perPose.data} name="per_pose" /> : null}
              </>
            ) : (
              <>
                <p className="lede">The parent&apos;s and each analogue&apos;s own value at every {member}, before pairing.</p>
                {perPoseValues.isError ? <p className="empty-state">{perPoseValues.error.message}</p> : null}
                {perPoseValues.data && table.data.rows.length ? <PlotlyFigure figure={perPoseValues.data} name="per_pose_values" /> : null}
              </>
            )}
            {rows.isError && !(pairs ? perPose.isError : perPoseValues.isError) ? <p className="empty-state">{rows.error.message}</p> : null}
            {rows.data ? <PerPoseTable
                rows={rows.data}
                unit={table.data.unit}
                fileName={`per_pose_${runId}.csv`}
                words={member === "conformer" ? { member, quantity: table.data.quantity ?? "value" } : undefined}
              /> : null}
          </>
        ) : null}
      </main>
      {traced !== null ? <LineageInspector runId={runId} candidate={traced} onClose={() => setTraced(null)} /> : null}
    </div>
  );
}
