import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { BlockInspector } from "./BlockInspector";
import { CONFLICT, ladderBlock } from "./fixture";

const REUSE = { blocks: 3, of: 6, label: "last run", basis: "stages whose inputs are unchanged since the last run" };
const LABELS = { paired_poses: "Paired poses", forcefield: "MMFF94 energy and strain" };

describe("the block inspector", () => {
  afterEach(cleanup);

  it("says nothing is selected rather than showing an empty panel", () => {
    render(<BlockInspector block={null} reuse={REUSE} labels={LABELS} />);
    expect(screen.getByRole("complementary", { name: "Block inspector" }).textContent).toContain(
      "No block selected",
    );
  });

  it("names the engine, the build of it installed here and what the block asks it for", () => {
    render(<BlockInspector block={ladderBlock()} reuse={REUSE} labels={LABELS} />);
    // The engine registry's own name for it, which is what the run record and the cache key carry. The screen used
    // to carry a prettier name of its own ("RDKit (MMFF94)"), which agreed with nothing else.
    expect(screen.getByText("rdkit")).toBeTruthy();
    const version = screen.getByTestId("inspector").querySelector('[data-fact="version"]')?.textContent ?? "";
    expect(version).toContain("2026.9.3");
    expect(version).toContain("index release");
    expect(screen.getByTestId("inspector").querySelector('[data-fact="task"]')?.textContent).toBe(
      "energy and strain of every pose",
    );
  });

  it("says a version it cannot read is not read here, rather than leaving a blank that reads as none", () => {
    const block = ladderBlock({
      identity: {
        engine: "xtb",
        version: null,
        version_basis: "UNKNOWN: xtb is not on PATH",
        task: "a GFN2 single point in the field and in vacuum",
        engine_note: "",
      },
    });
    render(<BlockInspector block={block} reuse={REUSE} labels={LABELS} />);
    const version = screen.getByTestId("inspector").querySelector('[data-fact="version"]')?.textContent ?? "";
    expect(version).toContain("not read here");
    expect(version).toContain("not on PATH");
  });

  it("says why a block names no engine, where it names none", () => {
    // The ladder row has no space for the reason, so it reads "none declared" there and the reason sits here.
    const block = ladderBlock({
      identity: {
        engine: "none declared",
        version: null,
        version_basis: "no engine is declared, so there is no build to read",
        task: "rank the paired ddE against the parent",
        engine_note: "smeltery does the arithmetic itself; no engine runs",
      },
    });
    render(<BlockInspector block={block} reuse={REUSE} labels={LABELS} />);
    const engine = screen.getByTestId("inspector").querySelector('[data-fact="engine"]')?.textContent ?? "";
    expect(engine).toContain("none declared");
    expect(engine).toContain("no engine runs");
  });

  it("names the block at the other end of what it reads, by its label", () => {
    render(<BlockInspector block={ladderBlock()} reuse={REUSE} labels={LABELS} />);
    const reads = screen.getByTestId("flows-reads").textContent ?? "";
    expect(reads).toContain("a paired pose ensemble for every candidate");
    expect(reads).toContain("Paired poses");
  });

  it("says what each knob accepts beside its value", () => {
    render(<BlockInspector block={ladderBlock()} reuse={REUSE} labels={LABELS} />);
    const row = screen.getByTestId("inspector").querySelector('[data-param="max_strain_kcal"]');
    expect(row?.querySelector('[data-cell="value"]')?.textContent).toBe("default none");
    const accepts = row?.querySelector('[data-cell="accepts"]')?.textContent ?? "";
    expect(accepts).toContain("a number");
    expect(accepts).toContain("or left unset");
  });

  it("says how a constraint conflict stands, naming the outcome in force", () => {
    render(<BlockInspector block={ladderBlock({ conflict: CONFLICT })} reuse={REUSE} labels={LABELS} />);
    const text = screen.getByTestId("inspector-conflict").textContent ?? "";
    expect(text).toContain("pinned the common core");
    expect(text).toContain("In force: Keep every mapped atom");
  });

  it("says plainly when no constraint above it conflicts", () => {
    render(<BlockInspector block={ladderBlock()} reuse={REUSE} labels={LABELS} />);
    expect(screen.getByTestId("inspector-conflict").textContent).toContain(
      "Nothing above this block handles a constraint differently",
    );
  });

  it("labels the reuse count with where it came from, so it cannot read as live", () => {
    render(<BlockInspector block={ladderBlock()} reuse={REUSE} labels={LABELS} />);
    const text = screen.getByTestId("inspector-reuse").textContent ?? "";
    expect(text).toContain("3 of 6");
    expect(screen.getByTestId("reuse-label").textContent).toBe("(last run)");
    expect(text).toContain("not in the last run");
  });
});
