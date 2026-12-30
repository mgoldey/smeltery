import type { Schemas } from "../../api/client";
import { paramText } from "../paramValue";

type LadderBlock = Schemas["LadderBlock"];
type ReuseProjection = Schemas["ReuseProjection"];
type BlockFlow = Schemas["BlockFlow"];

const muted = { color: "var(--ink-muted)" } as const;

/**
 * The inspector for the SELECTED block: what it is (engine, which build of it, what it asks that engine for), what
 * it reads and what reads it, every knob with what that knob accepts, how its constraint conflict stands, and what
 * reuse the baseline projects.
 *
 * Every count here that came from an earlier run is printed with where it came from, so nothing on this panel reads
 * as a measurement of the run in front of you.
 */
export function BlockInspector({
  block,
  reuse,
  labels,
}: {
  block: LadderBlock | null;
  reuse: ReuseProjection;
  /** Block key -> label, for naming the blocks at the other end of each flow. */
  labels: Record<string, string>;
}) {
  if (!block)
    return (
      <aside className="inspector" aria-label="Block inspector">
        <h2>No block selected</h2>
        <p className="lede">Select a block in the ladder or the palette to see what it is and what it reads.</p>
      </aside>
    );
  const conflict = block.conflict;
  const inForce = conflict?.outcomes.find((o) => o.in_force);
  return (
    <aside className="inspector" aria-label="Block inspector" data-testid="inspector" data-block={block.key}>
      <h2>{block.label}</h2>
      <p className="lede">{block.summary || "No summary."}</p>

      <h3>What it is</h3>
      <dl className="facts">
        <dt style={muted}>Engine</dt>
        <dd data-fact="engine">
          {block.identity.engine}
          {block.identity.engine_note ? (
            // A block with no engine to name says why here rather than on the ladder, where the row has no room:
            // smeltery's own arithmetic, a package the engine registry does not key, or one the provider decides.
            <span style={muted}> · {block.identity.engine_note}</span>
          ) : null}
        </dd>
        <dt style={muted}>Version</dt>
        <dd data-fact="version">
          {block.identity.version ? <span className="mono">{block.identity.version}</span> : "not read here"}
          <span style={muted}> · {block.identity.version_basis}</span>
        </dd>
        <dt style={muted}>Task</dt>
        <dd data-fact="task">{block.identity.task}</dd>
        <dt style={muted}>Runs</dt>
        <dd data-fact="phase">
          {block.phase} phase, as a {block.role} stage
          {block.implicit ? " (always; it is not placed)" : ""}
        </dd>
      </dl>

      <h3>Reads from</h3>
      <Flows flows={block.reads} labels={labels} kind="reads" />
      <h3>Read by</h3>
      <Flows flows={block.read_by} labels={labels} kind="read-by" />

      <h3>Knobs</h3>
      {block.params.length === 0 ? (
        <p style={muted}>This block has no knobs.</p>
      ) : (
        <table className="grid" aria-label={`${block.label} knobs`}>
          <thead>
            <tr>
              <th>Knob</th>
              <th>Value</th>
              <th>Accepts</th>
            </tr>
          </thead>
          <tbody>
            {block.params.map((p) => (
              <tr key={p.name} data-param={p.name}>
                <td className="mono">{p.name}</td>
                <td className="mono" data-cell="value">
                  {paramText(p.value) || (p.required ? "required, unset" : `default ${paramText(p.default) || "none"}`)}
                </td>
                <td data-cell="accepts">
                  {p.accepts}
                  {p.optional ? <span style={muted}>, or left unset</span> : null}
                  {p.help ? <span style={muted}> — {p.help}</span> : null}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      <h3>Constraint</h3>
      {conflict ? (
        <p data-testid="inspector-conflict">
          {conflict.sentence}{" "}
          <strong>
            In force: {inForce ? inForce.text : "nothing yet — choose an outcome on the card."}
          </strong>
        </p>
      ) : (
        <p style={muted} data-testid="inspector-conflict">
          Nothing above this block handles a constraint differently.
        </p>
      )}

      <h3>Reuse</h3>
      <p data-testid="inspector-reuse">
        <span className="num">{reuse.blocks}</span> of <span className="num">{reuse.of}</span> stages would start
        from an earlier result <span data-testid="reuse-label">({reuse.label})</span>, not be recomputed. This block:{" "}
        {block.reuse.basis}.
      </p>
    </aside>
  );
}

function Flows({
  flows,
  labels,
  kind,
}: {
  flows: BlockFlow[];
  labels: Record<string, string>;
  kind: string;
}) {
  return (
    <ul className="flow-list" data-testid={`flows-${kind}`}>
      {flows.map((f, i) => (
        <li key={i} className="flow-item" data-flow-block={f.block ?? undefined}>
          <span>{f.text}</span>
          {f.block ? <span className="from">{labels[f.block] ?? f.block}</span> : null}
        </li>
      ))}
    </ul>
  );
}
