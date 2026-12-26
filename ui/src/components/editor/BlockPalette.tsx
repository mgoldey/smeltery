import type { Schemas } from "../../api/client";

export type PaletteGroup = Schemas["PaletteGroup"];
export type PaletteBlock = Schemas["PaletteBlock"];
export type InsertionPoint = Schemas["InsertionPoint"];

/**
 * The palette: every block a run can hold, grouped by the step it belongs to, each group saying how many it holds.
 *
 * A block shows what it takes and what it gives in words -- the sentences the API returns, never an artefact key --
 * and a verdict about the place CHOSEN in the ladder. With no place chosen there is no verdict, because a verdict
 * about no place would read as a judgement on the block itself, and a block is not good or bad: it fits a place, or
 * it does not, for a reason that names that place.
 */
export function BlockPalette({
  groups,
  chosen,
  selected,
  disabled,
  onSelect,
  onPlace,
}: {
  groups: PaletteGroup[];
  chosen: InsertionPoint | null;
  /** The block whose details the inspector shows. */
  selected: string | null;
  disabled: boolean;
  onSelect: (key: string) => void;
  onPlace: (key: string) => void;
}) {
  return (
    <section className="palette" aria-label="Block palette" data-testid="palette">
      <h2>Blocks</h2>
      <p className="lede" data-testid="palette-lede">
        {chosen
          ? `Verdicts are about the place you chose: ${chosen.name}.`
          : "Choose a place in the ladder to see which of these fit there."}
      </p>
      {groups.map((g) => (
        <section key={g.key} className="palette-group" data-group={g.key}>
          <h3>
            {g.label} <span className="palette-count" data-testid={`count-${g.key}`}>{g.count}</span>
          </h3>
          <ul className="palette-list">
            {g.blocks.map((b) => (
              <PaletteEntry
                key={b.key}
                block={b}
                chosen={chosen}
                isSelected={selected === b.key}
                disabled={disabled}
                onSelect={onSelect}
                onPlace={onPlace}
              />
            ))}
          </ul>
        </section>
      ))}
    </section>
  );
}

function PaletteEntry({
  block,
  chosen,
  isSelected,
  disabled,
  onSelect,
  onPlace,
}: {
  block: PaletteBlock;
  chosen: InsertionPoint | null;
  isSelected: boolean;
  disabled: boolean;
  onSelect: (key: string) => void;
  onPlace: (key: string) => void;
}) {
  const fits = block.verdict?.fits === true;
  return (
    <li
      className="palette-block"
      data-block={block.key}
      data-placed={block.placed || undefined}
      data-fits={block.verdict ? String(fits) : undefined}
      data-unavailable={block.unavailable ? "true" : undefined}
    >
      <button
        type="button"
        className="palette-pick"
        aria-pressed={isSelected}
        onClick={() => onSelect(block.key)}
      >
        <span className="palette-name">{block.label}</span>
        {block.placed ? <span className="palette-badge">in this run</span> : null}
      </button>
      <dl className="flow">
        <dt>Takes</dt>
        <dd data-testid={`takes-${block.key}`}>{block.takes.join("; ")}</dd>
        <dt>Gives</dt>
        <dd data-testid={`gives-${block.key}`}>{block.gives.join("; ")}</dd>
        {/*
          An analogue's pose is paired to its parent's by copying the common core exactly, so pose noise cancels in a
          difference. Whether a block keeps that core fixed decides whether the cancellation survives it, and three
          blocks treat it three ways. "Not stated" is shown as itself: it is not the same as changing nothing.
        */}
        <dt>Geometry</dt>
        <dd data-testid={`geometry-${block.key}`}>{block.geometry || "not stated"}</dd>
      </dl>
      {/*
        A block whose engine is absent stays listed and stays addable: a pipeline is a document, and whether it runs
        on this machine is a different question from whether it is worth writing. Hiding it would answer "where did
        that block go?" with silence.
      */}
      {block.unavailable ? (
        <p className="verdict-line" data-testid={`unavailable-${block.key}`} data-fits="false">
          {block.unavailable}
        </p>
      ) : null}
      {block.verdict ? (
        <p className="verdict-line" data-testid={`verdict-${block.key}`} data-fits={String(fits)}>
          {block.verdict.text}
        </p>
      ) : null}
      {fits && chosen ? (
        <button
          type="button"
          className="primary"
          disabled={disabled}
          data-testid={`place-${block.key}`}
          onClick={() => onPlace(block.key)}
        >
          Place {block.label} {chosen.name}
        </button>
      ) : null}
    </li>
  );
}
