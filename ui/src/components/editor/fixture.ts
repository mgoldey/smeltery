/**
 * Shapes for the editor's own tests, built from the API types so a change to a response breaks the test rather than
 * leaving it asserting against a shape the server no longer sends.
 */
import type { Schemas } from "../../api/client";

export type LadderBlock = Schemas["LadderBlock"];
export type PaletteBlock = Schemas["PaletteBlock"];
export type InsertionPoint = Schemas["InsertionPoint"];

export const PLACE: InsertionPoint = {
  id: "pocket>forcefield",
  name: "after Pocket field, before MMFF94 energy and strain",
  after: "pocket",
  before: "forcefield",
};

export function paletteBlock(over: Partial<PaletteBlock> = {}): PaletteBlock {
  return {
    key: "posebusters",
    label: "PoseBusters",
    summary: "Every pose must pass; a failure stops the run.",
    takes: ["a paired pose ensemble for every candidate"],
    gives: ["nothing later stages read: a failing pose stops the run"],
    placed: false,
    verdict: null,
    geometry: "changes no geometry",
    unavailable: "",
    ...over,
  };
}

export function ladderBlock(over: Partial<LadderBlock> = {}): LadderBlock {
  return {
    key: "forcefield",
    label: "MMFF94 energy and strain",
    summary: "Recorded per pose; a gate only when max_strain_kcal is set.",
    phase: "score",
    role: "recorded",
    implicit: false,
    identity: {
      engine: "rdkit",
      version: "2026.9.3",
      version_basis: "VERIFIED: index release 2026.9.3 (immutable)",
      task: "energy and strain of every pose",
      engine_note: "",
    },
    reads: [{ text: "a paired pose ensemble for every candidate", block: "paired_poses" }],
    read_by: [{ text: "nothing the cut reads: strain is recorded", block: null }],
    params: [
      {
        name: "max_strain_kcal",
        kind: "float",
        value: null,
        default: null,
        accepts: "a number",
        required: false,
        optional: true,
        choices: [],
        help: "reject a pose above this strain",
      },
    ],
    candidates_in: 4,
    candidates_out: 4,
    conflict: null,
    reuse: { from_baseline: false, basis: "not in the last run" },
    issues: [],
    ...over,
  };
}

export const CONFLICT: NonNullable<LadderBlock["conflict"]> = {
  block: "forcefield",
  with_block: "paired_poses",
  sentence:
    "MMFF94 measures strain with every atom free to move, while Paired poses pinned the common core, so the " +
    "strain of a pinned pose includes the pinning as well as the analogue's own.",
  outcomes: [
    {
      id: "pinned",
      text: "Keep every mapped atom exactly where the parent's pose put it.",
      in_force: true,
      method: "paired_poses",
      params: { relax_unmapped: false },
    },
    {
      id: "relax_unmapped",
      text: "Relax the atoms the core map does not cover, the core still pinned.",
      in_force: false,
      method: "paired_poses",
      params: { relax_unmapped: true },
    },
  ],
};
