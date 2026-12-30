import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { LadderTime, StageLadder, candidateWords, secondsByStage, type Stage, type Step } from "./StageLadder";

afterEach(cleanup);

const stage = (over: Partial<Stage> & Pick<Stage, "stage">): Stage => ({
  label: over.stage,
  kind: "gate",
  candidates_in: 7,
  candidates_out: 7,
  seconds: null,
  unranked: false,
  role: "gate",
  rung: "check",
  settings: [],
  settings_from: null,
  takes: ["a paired pose ensemble for every candidate"],
  gives: [],
  summary: "",
  ...over,
});

const step = (s: string, seconds: number | null): Step => ({ stage: s, kind: "gate", seconds, settings: {} });

describe("what a stage took and passed on", () => {
  it("says an unranked cut ranked nobody rather than printing a zero", () => {
    expect(candidateWords(stage({ stage: "cut", candidates_in: 6, candidates_out: null, unranked: true }))).toBe(
      "6 in, none ranked",
    );
  });

  it("tells a count of none from a count that was never recorded", () => {
    expect(candidateWords(stage({ stage: "x", candidates_in: null, candidates_out: null }))).toBe("not recorded");
    expect(candidateWords(stage({ stage: "x", candidates_in: 7, candidates_out: 4 }))).toBe("7 → 4");
  });
});

describe("where each row's seconds come from", () => {
  it("prefers the stage log, which is the only place every row's seconds exist", () => {
    // `/stages` reports null for every row but the measurement; `/lineage` serves the stage log's own figures.
    const stages = [stage({ stage: "pocket" }), stage({ stage: "field_interaction", kind: "measure", seconds: 12.3 })];
    const got = secondsByStage(stages, [step("pocket", 8.4), step("field_interaction", 12.3)]);
    expect(got.get("pocket")).toBe(8.4);
    expect(got.get("field_interaction")).toBe(12.3);
  });

  it("leaves a row the stage log has no entry for out, rather than calling it nought", () => {
    const stages = [stage({ stage: "parity" }), stage({ stage: "cut", kind: "rank" })];
    const got = secondsByStage(stages, [step("parity", null)]);
    expect(got.has("parity")).toBe(false);
    expect(got.has("cut")).toBe(false);
  });
});

describe("the ladder", () => {
  const stages = [
    stage({ stage: "parity", label: "Electron parity", summary: "Refuses an odd electron count." }),
    stage({
      stage: "field_interaction",
      label: "Field interaction (ferric RHF)",
      kind: "measure",
      gives: ["per-pose field interaction energy, kcal/mol"],
    }),
  ];

  it("says what each stage takes and gives in words, and opens on a click", () => {
    const onPick = vi.fn();
    render(
      <StageLadder stages={stages} seconds={secondsByStage(stages, [step("parity", null)])} selected={null} onPick={onPick} />,
    );
    const row = document.querySelector('[data-stage="field_interaction"]') as HTMLButtonElement;
    expect(row.textContent).toContain("Takes a paired pose ensemble for every candidate");
    expect(row.textContent).toContain("Gives per-pose field interaction energy, kcal/mol");
    row.click();
    expect(onPick).toHaveBeenCalledWith("field_interaction", row);
  });

  it("says a gate passes its candidates through rather than claiming it gives nothing at all", () => {
    render(<StageLadder stages={stages} seconds={new Map()} selected={null} onPick={vi.fn()} />);
    const row = document.querySelector('[data-stage="parity"]') as HTMLButtonElement;
    expect(row.textContent).toContain("passes its candidates through");
  });

  it("marks exactly the row whose panel is showing", () => {
    render(<StageLadder stages={stages} seconds={new Map()} selected="parity" onPick={vi.fn()} />);
    expect(document.querySelectorAll('[aria-current="true"]')).toHaveLength(1);
    expect(document.querySelector('[data-stage="parity"]')?.getAttribute("aria-current")).toBe("true");
  });

  it("says a row's seconds are not recorded rather than showing nought", () => {
    render(<StageLadder stages={stages} seconds={new Map([["field_interaction", 2298.1]])} selected={null} onPick={vi.fn()} />);
    expect(document.querySelector('[data-stage="parity"]')?.textContent).toContain("Seconds not recorded");
    expect(document.querySelector('[data-stage="field_interaction"]')?.textContent).toContain("38 min 18.1 s");
  });

  it("never claims a row was computed here or served from the store", () => {
    render(<StageLadder stages={stages} seconds={new Map()} selected={null} onPick={vi.fn()} />);
    for (const row of document.querySelectorAll("button.stage")) {
      expect(row.textContent).toContain("Computed here or served from the store: not recorded");
    }
  });
});

describe("how long it took", () => {
  const stages = [
    stage({ stage: "pocket" }),
    stage({ stage: "parity" }),
    stage({ stage: "field_interaction", kind: "measure" }),
  ];

  it("sums only the rows that carry a figure, and names the rows it left out", () => {
    render(
      <LadderTime
        stages={stages}
        seconds={new Map([
          ["pocket", 8.4],
          ["field_interaction", 51.6],
        ])}
      />,
    );
    const table = screen.getByTestId("trace-time").textContent ?? "";
    expect(table).toContain("rows 1, 3");
    expect(table).toContain("1 min 0 s");
    // row 2 has no figure and is named as left out, not folded into the total
    expect(table).toContain("rows 2");
    expect(table).toContain("not in the total below");
  });

  it("says nothing about what was served when the record says nothing about reuse", () => {
    render(<LadderTime stages={stages} seconds={new Map()} />);
    const said = screen.getByTestId("trace-time-served").textContent ?? "";
    expect(said).toContain("not recorded");
    expect(said).toContain("says nothing about reuse");
    expect(said).not.toContain("none served"); // not recorded and none served are different facts
  });

  it("names the served rows when the record names them, and sums the seconds they carry", () => {
    render(<LadderTime stages={stages} seconds={new Map()} served={new Set([stages[1]!.stage])} />);
    const said = screen.getByTestId("trace-time-served").textContent ?? "";
    expect(said).toContain("rows 2");
    // a served row is recorded with seconds: null rather than nought, so the honest sum is none
    expect(said).toContain("no seconds: served rows record none");
  });

  it("says none served for a run that was offered a store and found nothing in it", () => {
    render(<LadderTime stages={stages} seconds={new Map()} served={new Set()} />);
    expect(screen.getByTestId("trace-time-served").textContent).toContain("none served");
  });

  it("sums the seconds of a served row that carries some", () => {
    const seconds = new Map([[stages[1]!.stage, 42]]);
    render(<LadderTime stages={stages} seconds={seconds} served={new Set([stages[1]!.stage])} />);
    // the record said so, and this table reports the record rather than ruling that a served row took no time
    expect(screen.getByTestId("trace-time-served").textContent).toContain("42");
  });

  it("has each row say which it was, so the row and the panel under it cannot disagree", () => {
    const { rerender } = render(
      <StageLadder stages={stages} seconds={new Map()} selected={null} onPick={() => {}} />,
    );
    // with no set, the row says not recorded rather than unknown, which would read as a failed read
    expect(screen.getByTestId("trace-ladder").textContent).toContain(
      "Computed here or served from the store: not recorded",
    );

    rerender(
      <StageLadder
        stages={stages}
        seconds={new Map()}
        selected={null}
        onPick={() => {}}
        served={new Set([stages[1]!.stage])}
      />,
    );
    const rows = document.querySelectorAll("button.stage");
    expect(rows[1]!.textContent).toContain("Served from the stage store");
    expect(rows[0]!.textContent).toContain("Computed in this run");
  });
});
