import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { BlockPalette } from "./BlockPalette";
import { PLACE, paletteBlock } from "./fixture";

const group = (blocks = [paletteBlock()]) => ({
  key: "checks",
  label: "Pose checks",
  count: blocks.length,
  blocks,
});

function draw(over: Partial<Parameters<typeof BlockPalette>[0]> = {}) {
  const onPlace = vi.fn();
  const onSelect = vi.fn();
  render(
    <BlockPalette
      groups={[group()]}
      chosen={null}
      selected={null}
      disabled={false}
      onSelect={onSelect}
      onPlace={onPlace}
      {...over}
    />,
  );
  return { onPlace, onSelect };
}

describe("the block palette", () => {
  afterEach(cleanup);

  it("asks for a place before it judges anything, and shows no verdict until one is chosen", () => {
    draw();
    expect(screen.getByTestId("palette-lede").textContent).toContain("Choose a place in the ladder");
    expect(screen.queryByTestId("verdict-posebusters")).toBeNull();
    expect(screen.queryByTestId("place-posebusters")).toBeNull();
  });

  it("reads what a block takes and gives in words, not as artefact keys", () => {
    draw();
    expect(screen.getByTestId("takes-posebusters").textContent).toBe("a paired pose ensemble for every candidate");
    expect(screen.getByTestId("gives-posebusters").textContent).toContain("a failing pose stops the run");
  });

  it("counts the blocks in each group", () => {
    draw({ groups: [group([paletteBlock(), paletteBlock({ key: "gfn2", label: "GFN2-xTB in the field" })])] });
    expect(screen.getByTestId("count-checks").textContent).toBe("2");
  });

  it("names the chosen place in its own heading note, so a verdict below it cannot read as floating", () => {
    draw({ chosen: PLACE });
    expect(screen.getByTestId("palette-lede").textContent).toContain(PLACE.name);
  });

  it("offers to place a block that fits the chosen place, and says where", () => {
    const { onPlace } = draw({
      chosen: PLACE,
      groups: [group([paletteBlock({ verdict: { fits: true, text: `Fits ${PLACE.name}.` } })])],
    });
    expect(screen.getByTestId("verdict-posebusters").textContent).toBe(`Fits ${PLACE.name}.`);
    const button = screen.getByTestId("place-posebusters");
    expect(button.textContent).toContain(PLACE.name);
    button.click();
    expect(onPlace).toHaveBeenCalledWith("posebusters");
  });

  it("gives the reason a block does not fit, and offers no way to place it there", () => {
    draw({
      chosen: PLACE,
      groups: [
        group([
          paletteBlock({
            key: "docking",
            label: "Dock the parent (Vina)",
            verdict: { fits: false, text: `Does not fit ${PLACE.name}: the funnel runs this before Pocket field.` },
          }),
        ]),
      ],
    });
    expect(screen.getByTestId("verdict-docking").textContent).toContain("the funnel runs this before Pocket field");
    expect(screen.queryByTestId("place-docking")).toBeNull();
  });

  it("marks a block already in the run rather than hiding it", () => {
    draw({ groups: [group([paletteBlock({ placed: true })])] });
    expect(screen.getByText("in this run")).toBeTruthy();
  });

  it("selects a block when its name is pressed", () => {
    const { onSelect } = draw();
    screen.getByRole("button", { name: /PoseBusters/ }).click();
    expect(onSelect).toHaveBeenCalledWith("posebusters");
  });
});
