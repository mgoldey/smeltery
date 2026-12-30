import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Ladder } from "./Ladder";
import { CONFLICT, ladderBlock } from "./fixture";

const PLACES = [
  { id: "inputs>paired_poses", name: "after the inputs, before Paired poses", after: null, before: "paired_poses" },
  { id: "paired_poses>pocket", name: "after Paired poses, before Pocket field", after: "paired_poses", before: "pocket" },
  { id: "pocket>end", name: "after Pocket field", after: "pocket", before: null },
];

const INPUTS = {
  campaign: "halogen",
  parent: "benzoic",
  candidates: { benzoic: "OC(=O)c1ccccc1", "4-F": "OC(=O)c1ccc(F)cc1" },
};

function draw(over: Partial<Parameters<typeof Ladder>[0]> = {}) {
  const onChoose = vi.fn();
  const onSelect = vi.fn();
  const onResolve = vi.fn();
  render(
    <Ladder
      inputs={INPUTS}
      blocks={[ladderBlock({ key: "paired_poses", label: "Paired poses" }), ladderBlock()]}
      places={PLACES}
      chosen={null}
      selected={null}
      disabled={false}
      onChoose={onChoose}
      onSelect={onSelect}
      onResolve={onResolve}
      {...over}
    />,
  );
  return { onChoose, onSelect, onResolve };
}

describe("the ladder", () => {
  afterEach(cleanup);

  it("offers the places as one radio group, each named for where it sits", () => {
    draw();
    const radios = screen.getByRole("radiogroup", { name: "Insertion point" });
    expect(radios).toBeTruthy();
    for (const place of PLACES) expect(screen.getByRole("radio", { name: place.name })).toBeTruthy();
  });

  it("marks the chosen place, and reports a choice by its id", () => {
    const { onChoose } = draw({ chosen: "paired_poses>pocket" });
    const radio = screen.getByRole("radio", { name: PLACES[1]!.name }) as HTMLInputElement;
    expect(radio.checked).toBe(true);
    const other = screen.getByRole("radio", { name: PLACES[2]!.name });
    other.click();
    expect(onChoose).toHaveBeenCalledWith("pocket>end");
  });

  it("moves the radio on the click, before the answer comes back", () => {
    // The answer travels through the address bar and then the palette's reply, so `chosen` arrives a moment after
    // the click. A radio that waits for it reads as a control that did not work: Playwright caught exactly this,
    // and a person would read it the same way.
    const { onChoose } = draw({ chosen: null });
    const radio = screen.getByRole("radio", { name: PLACES[2]!.name }) as HTMLInputElement;
    radio.click();
    expect(radio.checked).toBe(true);
    expect(onChoose).toHaveBeenCalledWith("pocket>end");
  });

  it("owns no card inside the radio group: the group's only children are its radios", () => {
    draw();
    const group = screen.getByRole("radiogroup", { name: "Insertion point" });
    expect(group.querySelector("article")).toBeNull();
    expect(group.querySelectorAll("button").length).toBe(0);
  });

  it("shows the inputs as a frozen row naming the candidates", () => {
    draw();
    const row = screen.getByTestId("inputs-row").textContent ?? "";
    expect(row).toContain("halogen");
    expect(row).toContain("benzoic, 4-F");
    expect(row).toContain("Frozen here");
  });

  it("marks a stage that always runs rather than pretending it was placed", () => {
    draw({ blocks: [ladderBlock({ key: "parity", label: "Electron parity", implicit: true })] });
    expect(screen.getByTestId("always-runs-parity").textContent).toBe("always runs");
  });

  it("says of each block whether it would be reused, with the basis beside it", () => {
    draw({
      blocks: [ladderBlock({ reuse: { from_baseline: true, basis: "unchanged since the last run" } })],
    });
    expect(screen.getByTestId("reuse-forcefield").textContent).toBe(
      "Would be reused: unchanged since the last run",
    );
  });

  it("selects a block when its card head is pressed", () => {
    const { onSelect } = draw();
    screen.getByRole("button", { name: /MMFF94 energy and strain/ }).click();
    expect(onSelect).toHaveBeenCalledWith("forcefield");
  });
});

describe("a constraint conflict on a card", () => {
  afterEach(cleanup);

  it("states it in one sentence and offers the two outcomes, the one in force marked", () => {
    draw({ blocks: [ladderBlock({ conflict: CONFLICT })] });
    const card = screen.getByTestId("conflict-forcefield");
    expect(card.textContent).toContain("pinned the common core");
    expect(screen.getByRole("radiogroup", { name: "How this constraint is handled" })).toBeTruthy();
    const inForce = screen.getByRole("radio", { name: /Keep every mapped atom/ }) as HTMLInputElement;
    const other = screen.getByRole("radio", { name: /Relax the atoms/ }) as HTMLInputElement;
    expect(inForce.checked).toBe(true);
    expect(other.checked).toBe(false);
    expect(card.textContent).toContain("In force.");
  });

  it("hands back the knob edit that puts the other outcome in force", () => {
    const { onResolve } = draw({ blocks: [ladderBlock({ conflict: CONFLICT })] });
    screen.getByRole("radio", { name: /Relax the atoms/ }).click();
    expect(onResolve).toHaveBeenCalledWith(CONFLICT.outcomes[1]);
  });

  it("puts the clicked outcome in force at once, before the edit comes back", () => {
    // The edit goes to the draft and the card is redrawn from the answer. Until then the radio shows what was
    // clicked: a choice that stays put for a round trip reads as a choice that was refused, and it is the failure
    // Playwright found here. `in_force` is the draft's own word and takes over as soon as it changes.
    draw({ blocks: [ladderBlock({ conflict: CONFLICT })] });
    const inForce = screen.getByRole("radio", { name: /Keep every mapped atom/ }) as HTMLInputElement;
    const other = screen.getByRole("radio", { name: /Relax the atoms/ }) as HTMLInputElement;
    other.click();
    expect(other.checked).toBe(true);
    expect(inForce.checked).toBe(false);
  });

  it("is absent when nothing above the block handles a constraint differently", () => {
    draw();
    expect(screen.queryByTestId("conflict-forcefield")).toBeNull();
  });
});
