import { useEffect, useState, type CSSProperties } from "react";
import type { Schemas } from "../../api/client";

export type LadderBlock = Schemas["LadderBlock"];
export type LadderInputs = Schemas["LadderInputs"];
export type InsertionPoint = Schemas["InsertionPoint"];
export type BlockOutcome = Schemas["BlockOutcome"];

/**
 * The ladder: the frozen inputs row, every stage the run executes as a card, and the named places between them.
 *
 * The funnel's order is fixed in code, so there is nothing to wire and nothing to drag. What the reader does here is
 * CHOOSE a place -- the radio group of slots -- and the palette then answers whether each block fits that place.
 *
 * The slots are one radio group whose only children are its radios, and the cards are siblings of it: the group is
 * laid out with `display: contents` so each radio lands in its own grid row between two cards. A radio group with
 * cards inside it would own buttons and nested groups, which is neither what a radio group is nor what a screen
 * reader can make sense of. `display: contents` keeps the group in the accessibility tree (Chromium 89+, Firefox 83+)
 * while taking its box out of the layout; e2e/pipeline_editor.spec.ts asserts the group is still found by role, so a
 * browser that dropped it would fail there rather than quietly.
 */
export function Ladder({
  inputs,
  blocks,
  places,
  chosen,
  selected,
  disabled,
  onChoose,
  onSelect,
  onResolve,
}: {
  inputs: LadderInputs;
  blocks: LadderBlock[];
  places: InsertionPoint[];
  chosen: string | null;
  selected: string | null;
  disabled: boolean;
  onChoose: (id: string) => void;
  onSelect: (key: string) => void;
  /** Put a conflict's other outcome in force: one knob edit, applied to the draft. */
  onResolve: (outcome: BlockOutcome) => void;
}) {
  // What the reader last clicked, so the radio moves under their hand. `chosen` is the answer that comes back
  // (through the address bar, then the palette's reply), and it arrives a moment later; a radio that waits for it
  // reads as a control that did not work. When it arrives it wins, so an id the ladder does not hold cannot stick.
  const [clicked, setClicked] = useState<string | null>(null);
  useEffect(() => setClicked(null), [chosen]);
  const shown = clicked ?? chosen;
  const names = Object.keys(inputs.candidates);
  return (
    <section className="ladder-wrap" aria-label="The run's stages">
      <h2>The run, top to bottom</h2>
      <p className="lede">
        The funnel runs in one fixed order, so a block has one place it can go. Choose a place to see what fits
        there.
      </p>
      <div className="ladder" data-testid="ladder">
        <div className="ladder-inputs" style={row(1)} data-testid="inputs-row">
          <h3>Inputs</h3>
          <p>
            Campaign <span className="mono">{inputs.campaign || "unset"}</span>, parent{" "}
            <span className="mono">{inputs.parent || "unset"}</span>,{" "}
            <span className="num">{names.length}</span> candidate{names.length === 1 ? "" : "s"}
            {names.length ? <>: <span className="mono">{names.join(", ")}</span></> : null}
          </p>
          <p className="lede">Frozen here: the candidate list is edited on the Ligands step, not by a block.</p>
        </div>
        <div
          role="radiogroup"
          aria-label="Insertion point"
          className="ladder-places"
          data-testid="places"
        >
          {places.map((place, i) => (
            <label key={place.id} className="ladder-place" style={row(2 + 2 * i)} data-place={place.id}>
              <input
                type="radio"
                name="insertion-point"
                value={place.id}
                checked={shown === place.id}
                onChange={() => {
                  setClicked(place.id);
                  onChoose(place.id);
                }}
              />
              <span>{place.name}</span>
            </label>
          ))}
        </div>
        {blocks.map((b, i) => (
          <BlockCard
            key={b.key}
            block={b}
            style={row(3 + 2 * i)}
            isSelected={selected === b.key}
            disabled={disabled}
            onSelect={onSelect}
            onResolve={onResolve}
          />
        ))}
      </div>
    </section>
  );
}

function row(n: number): CSSProperties {
  return { gridRow: n };
}

function BlockCard({
  block,
  style,
  isSelected,
  disabled,
  onSelect,
  onResolve,
}: {
  block: LadderBlock;
  style: CSSProperties;
  isSelected: boolean;
  disabled: boolean;
  onSelect: (key: string) => void;
  onResolve: (outcome: BlockOutcome) => void;
}) {
  const errors = block.issues.filter((i) => i.level === "error");
  return (
    <article
      className="block-card"
      style={style}
      data-block={block.key}
      data-role={block.role}
      data-selected={isSelected || undefined}
    >
      <button type="button" className="block-head" aria-pressed={isSelected} onClick={() => onSelect(block.key)}>
        <span className="block-name">{block.label}</span>
        <span className="block-engine mono">
          {block.identity.engine}
          {block.identity.version ? ` ${block.identity.version}` : ""}
        </span>
        {block.implicit ? (
          <span className="palette-badge" data-testid={`always-runs-${block.key}`}>
            always runs
          </span>
        ) : null}
      </button>
      <p className="block-task">{block.identity.task}</p>
      <p className="block-reuse" data-testid={`reuse-${block.key}`}>
        {block.reuse.from_baseline ? "Would be reused: " : "Would be recomputed: "}
        {block.reuse.basis}
      </p>
      {block.conflict ? (
        <ConflictChoice conflict={block.conflict} disabled={disabled} onResolve={onResolve} />
      ) : null}
      {errors.length ? (
        <ul className="issues" aria-label={`${block.label} issues`}>
          {errors.map((e, i) => (
            <li key={i} className="issue" data-level={e.level}>
              <span className="issue-level">{e.level}</span>
              <span>{e.message}</span>
            </li>
          ))}
        </ul>
      ) : null}
    </article>
  );
}

/**
 * A constraint this block and one above it handle differently, stated in one sentence, with the two outcomes the
 * config actually has and the one in force marked. A constraint is not something to read past: the choice between
 * the two outcomes is the only way through, so it is on the card rather than in a warning list.
 */
export function ConflictChoice({
  conflict,
  disabled,
  onResolve,
}: {
  conflict: NonNullable<LadderBlock["conflict"]>;
  disabled: boolean;
  onResolve: (outcome: BlockOutcome) => void;
}) {
  // Putting the other outcome in force is an edit to the draft, and the card is redrawn from the answer. Until that
  // answer comes back the radio shows what was clicked, because a choice that stays put for a round trip reads as a
  // choice that was refused. `in_force` is the draft's own word and wins as soon as it changes.
  const inForce = conflict.outcomes.find((o) => o.in_force)?.id ?? null;
  const [clicked, setClicked] = useState<string | null>(null);
  useEffect(() => setClicked(null), [inForce]);
  const shown = clicked ?? inForce;
  return (
    <div className="conflict" data-testid={`conflict-${conflict.block}`}>
      <p className="conflict-sentence">{conflict.sentence}</p>
      <div role="radiogroup" aria-label="How this constraint is handled" className="conflict-outcomes">
        {conflict.outcomes.map((o) => (
          <label key={o.id} className="conflict-outcome" data-outcome={o.id} data-in-force={o.in_force || undefined}>
            <input
              type="radio"
              name={`conflict-${conflict.block}`}
              value={o.id}
              checked={shown === o.id}
              disabled={disabled}
              onChange={() => {
                setClicked(o.id);
                onResolve(o);
              }}
            />
            <span>
              {o.text}
              {o.in_force ? <strong className="conflict-in-force"> In force.</strong> : null}
            </span>
          </label>
        ))}
      </div>
    </div>
  );
}
