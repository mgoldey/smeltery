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

/** Where a stage's numbers came from: computed in this run, or served from the stage store. Not a question this
 * app can answer about any run -- see `REUSE_UNRECORDED`. One word for one thing, so the cell says "not recorded"
 * rather than "unknown", which would read as a failed read. */
const REUSE_CELL = "Computed here or served from the store: not recorded";

export function StageLadder({
  stages,
  seconds,
  selected,
  onPick,
}: {
  stages: readonly Stage[];
  seconds: Map<string, number>;
  selected: string | null;
  onPick: (stage: string, el: HTMLElement) => void;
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
                {REUSE_CELL}
              </span>
            </button>
          </li>
        );
      })}
    </ol>
  );
}

/**
 * What the run's recorded seconds add up to, and what is left out of that sum.
 *
 * Deliberately not one total. A row with no seconds is three different facts -- a stage that is never timed, a
 * stage the record holds no log entry for, and a stage served from the store (recorded with `seconds: null` rather
 * than nought) -- and a single figure would quietly fold all three into the run's wall time. The served row says
 * "not recorded" rather than "none", because no route serves `results.reuse` and nothing here can tell.
 */
export function LadderTime({
  stages,
  seconds,
}: {
  stages: readonly Stage[];
  seconds: Map<string, number>;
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
          <td>not recorded</td>
          <td className="num">
            not recorded: no route serves this run&apos;s reuse block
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
