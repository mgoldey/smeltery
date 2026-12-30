import type { Schemas } from "../api/client";
import { secondsWords } from "./pairTests";

export type Stage = Schemas["RunStages"]["stages"][number];
export type Step = Schemas["Lineage"]["steps"][number];

/** How many candidates a stage took and passed on, in the funnel's own terms. An unranked cut passed nobody on,
 * which is not the same as passing zero candidates on, so it is said in words rather than as "0". */
export function candidateWords(s: Stage): string {
  if (s.unranked) return `${s.candidates_in ?? "?"} in, none ranked`;
  if (s.candidates_in === null && s.candidates_out === null)
    return "not recorded";
  if (s.candidates_in === s.candidates_out) return `${s.candidates_in} through`;
  return `${s.candidates_in ?? "?"} → ${s.candidates_out ?? "?"}`;
}

/**
 * Each stage's recorded seconds, by stage name, from both routes that carry them.
 *
 * `GET /api/runs/{id}/stages` reads `seconds` off `results.funnel`, which now holds the time of every stage that
 * ran: `planning.funnel_counts` once copied four keys and dropped it, so every row but the measurement read null,
 * and a run recorded before that fix still does. `GET /api/runs/{id}/lineage` serves the stage log
 * (`results.stages`), which those older runs do carry, so the log is laid over the funnel's figures and an old run
 * shows its times too. The log holds no entry for the parity gate or the cut, so for those two the funnel is the
 * only source; a stage neither carries stays null, which means not recorded rather than nought.
 */
export function secondsByStage(
  stages: readonly Stage[],
  steps: readonly Step[] | undefined,
): Map<string, number> {
  const out = new Map<string, number>();
  for (const s of stages) if (s.seconds !== null) out.set(s.stage, s.seconds);
  for (const s of steps ?? [])
    if (s.seconds !== null && s.seconds !== undefined)
      out.set(s.stage, s.seconds);
  return out;
}

/**
 * Where a stage's numbers came from, in the row's own words.
 *
 * `served` is the set `GET /api/runs/{id}/reuse` reports as served, and undefined for a run whose record says
 * nothing about reuse, which is not a question this app can answer and is said as "not recorded" rather than
 * "unknown": unknown would read as a failed read. With the set in hand a row says which it was, so the row and the
 * panel under it cannot disagree.
 */
function reuseCell(
  stage: string,
  served: ReadonlySet<string> | undefined,
): string {
  if (served === undefined)
    return "Computed here or served from the store: not recorded";
  return served.has(stage)
    ? "Served from the stage store"
    : "Computed in this run";
}

export function StageLadder({
  stages,
  seconds,
  selected,
  onPick,
  served,
}: {
  stages: readonly Stage[];
  seconds: Map<string, number>;
  selected: string | null;
  onPick: (stage: string, el: HTMLElement) => void;
  served?: ReadonlySet<string>;
}) {
  return (
    <ol className="ladder" data-testid="trace-ladder">
      {stages.map((s, i) => {
        const t = seconds.get(s.stage);
        return (
          <li key={s.stage}>
            <span className="rail" aria-hidden="true">
              <span className="dot">{i + 1}</span>
              <span className="wire" />
            </span>
            <button
              type="button"
              className="stage"
              data-stage={s.stage}
              aria-current={selected === s.stage ? "true" : undefined}
              aria-controls="trace-panel"
              onClick={(e) => onPick(s.stage, e.currentTarget)}
            >
              <span className="name">
                {i + 1}. {s.label}
              </span>
              <span className="takes">
                {s.takes.length
                  ? `Takes ${s.takes.join(", and ")}. `
                  : "Takes nothing the catalog names. "}
                {s.gives.length
                  ? `Gives ${s.gives.join(", and ")}.`
                  : "Gives nothing on: it passes its candidates through."}
              </span>
              <span className="count">{candidateWords(s)}</span>
              <span className="where">
                <b>
                  {t === undefined ? "Seconds not recorded" : secondsWords(t)}
                </b>
                {reuseCell(s.stage, served)}
              </span>
            </button>
          </li>
        );
      })}
    </ol>
  );
}

/**
 * The seconds the served rows carry, as words.
 *
 * A stage served from the store is recorded with `seconds: null`, so the honest sum is usually none: the work was
 * not done in this run and there is nothing to add up. Where a served row does carry seconds, they are summed and
 * shown, because the record said so and this table reports the record.
 */
function servedSum(
  stages: readonly Stage[],
  seconds: Map<string, number>,
  served: ReadonlySet<string>,
): string {
  const rows = stages.filter((s) => served.has(s.stage));
  if (!rows.length) return "none served";
  const timed = rows.filter((s) => seconds.has(s.stage));
  if (!timed.length) return "no seconds: served rows record none";
  return secondsWords(
    timed.reduce((t, s) => t + (seconds.get(s.stage) ?? 0), 0),
  );
}

/**
 * What the run's recorded seconds add up to, and what is left out of that sum.
 *
 * Deliberately not one total. A row with no seconds is three different facts -- a stage that is never timed, a
 * stage the record holds no log entry for, and a stage served from the store (recorded with `seconds: null` rather
 * than nought) -- and a single figure would quietly fold all three into the run's wall time.
 *
 * `served` names the stages `GET /api/runs/{id}/reuse` reports as served, and is undefined for a run whose record
 * says nothing about reuse (it was offered no store, or the read failed). Undefined and empty are different facts
 * and the row says which: not recorded, against none served.
 */
export function LadderTime({
  stages,
  seconds,
  served,
}: {
  stages: readonly Stage[];
  seconds: Map<string, number>;
  served?: ReadonlySet<string>;
}) {
  const numbered = new Map(stages.map((s, i) => [s.stage, i + 1]));
  const timed = stages.filter((s) => seconds.has(s.stage));
  const untimed = stages.filter((s) => !seconds.has(s.stage));
  const total = timed.reduce((t, s) => t + (seconds.get(s.stage) ?? 0), 0);
  const rows = (list: readonly Stage[]) =>
    list.length
      ? `rows ${list.map((s) => numbered.get(s.stage)).join(", ")}`
      : "no rows";
  return (
    <table className="grid" data-testid="trace-time">
      <caption className="lede">
        Not an assertion about the run's wall time: each row is the sum of the
        ladder rows it names, and those rows carry the same seconds.
      </caption>
      <thead>
        <tr>
          <th>Where the work happened</th>
          <th>Ladder rows</th>
          <th className="num">Seconds they sum to</th>
        </tr>
      </thead>
      <tbody>
        <tr>
          <td>Timed</td>
          <td>{rows(timed)}</td>
          <td className="num">{timed.length ? secondsWords(total) : "—"}</td>
        </tr>
        <tr data-testid="trace-time-served">
          <td>Served from the store</td>
          <td>
            {served === undefined
              ? "not recorded"
              : rows(stages.filter((s) => served.has(s.stage)))}
          </td>
          <td className="num">
            {served === undefined
              ? "not recorded: this run's record says nothing about reuse"
              : servedSum(stages, seconds, served)}
          </td>
        </tr>
        <tr>
          <td>No recorded seconds</td>
          <td>{rows(untimed)}</td>
          <td className="num">
            {untimed.length ? "not in the total below" : "—"}
          </td>
        </tr>
        <tr>
          <td>
            <strong>Every row with a recorded figure</strong>
          </td>
          <td>{rows(timed)}</td>
          <td className="num">
            <strong>{timed.length ? secondsWords(total) : "—"}</strong>
          </td>
        </tr>
      </tbody>
    </table>
  );
}
