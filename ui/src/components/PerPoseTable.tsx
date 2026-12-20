import { useState } from "react";
import type { Schemas } from "../api/client";
import { downloadText } from "./download";

export type PerPoseRow = Schemas["PerPoseRow"];
type Key = keyof PerPoseRow;

/** What the columns are called: a docking run's ΔE_int per pose by default; an absorption run names its own quantity
 * and calls each repeat a conformer. */
export type Words = { member: string; quantity: string };
const POSE_WORDS: Words = { member: "pose", quantity: "ΔE_int" };
const cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);
const paired = (w: Words) => (w.quantity === "ΔE_int" ? "Paired ΔΔE" : `Δ ${w.quantity}`);

const COLUMNS: { key: Key; label: (unit: string, w: Words) => string; num: boolean }[] = [
  { key: "candidate", label: () => "Candidate", num: false },
  { key: "pose", label: (_u, w) => cap(w.member), num: true },
  { key: "value", label: (u, w) => `${w.quantity} (${u})`, num: true },
  { key: "parent_value", label: (u, w) => `Parent ${w.quantity} (${u})`, num: true },
  { key: "paired", label: (u, w) => `${paired(w)} (${u})`, num: true },
];

/** RFC 4180 field: quoted (quotes doubled) when it holds a comma, quote or line break. */
const field = (v: string | number) => {
  const s = String(v);
  return /[",\r\n]/.test(s) ? `"${s.replaceAll('"', '""')}"` : s;
};

/** The rows as CSV text, one line per row in the order given, under the same column labels as the table. */
export function perPoseCsv(rows: PerPoseRow[], unit: string, words: Words = POSE_WORDS): string {
  const head = COLUMNS.map((c) => field(c.label(unit, words)));
  const body = rows.map((r) => COLUMNS.map((c) => field(r[c.key])).join(","));
  return [head.join(","), ...body].join("\r\n") + "\r\n";
}

/** Every (ligand, pose) value the paired ΔΔE is built from, sortable by any column, exportable as CSV. */
export function PerPoseTable({
  rows,
  unit,
  fileName,
  words = POSE_WORDS,
}: {
  rows: PerPoseRow[];
  unit: string;
  fileName: string;
  words?: Words;
}) {
  const [sort, setSort] = useState<{ key: Key; dir: 1 | -1 } | null>(null);
  const shown = sort
    ? [...rows].sort((a, b) => {
        const x = a[sort.key];
        const y = b[sort.key];
        return (typeof x === "string" ? x.localeCompare(y as string) : (x as number) - (y as number)) * sort.dir;
      })
    : rows;
  return (
    <>
      <p>
        <button type="button" onClick={() => downloadText(fileName, perPoseCsv(shown, unit, words), "text/csv;charset=utf-8")}>
          Export CSV
        </button>
      </p>
      <table className="grid" aria-label="Per-pose values">
        <thead>
          <tr>
            {COLUMNS.map((c) => (
              <th
                key={c.key}
                className={c.num ? "num" : undefined}
                aria-sort={sort?.key === c.key ? (sort.dir === 1 ? "ascending" : "descending") : "none"}
              >
                <button
                  type="button"
                  className="link"
                  onClick={() => setSort({ key: c.key, dir: sort?.key === c.key ? (-sort.dir as 1 | -1) : 1 })}
                >
                  {c.label(unit, words)}
                </button>
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {shown.map((r) => (
            <tr key={`${r.candidate}/${r.pose}`}>
              <td>{r.candidate}</td>
              <td className="num">{r.pose}</td>
              <td className="num">{r.value.toFixed(3)}</td>
              <td className="num">{r.parent_value.toFixed(3)}</td>
              <td className="num">{r.paired.toFixed(3)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </>
  );
}
