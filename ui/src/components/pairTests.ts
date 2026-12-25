/**
 * The two comparisons the cut makes, put into words the same way everywhere they appear.
 *
 * `smeltery.funnel.resolved` resolves a pair when |Δmean| > z·hypot(sem_a, sem_b) AND |Δmean| > floor, both strict,
 * and resolves nothing at all when either standard error is not a finite number. The verdict itself is therefore
 * never decided here: it is
 * read from `GET /api/runs/{id}/resolved`, which is that predicate's own answer. What these functions do is state
 * the two comparisons behind the verdict, so a reader can see which of the two a pair failed -- a pair can clear the
 * floor and fail the z test, and a sentence that only said "not resolved" would hide which.
 */

/** A measurement as the ΔΔE table carries it: enough to restate the two comparisons. */
export interface Measured {
  candidate: string;
  mean: number;
  sem: number;
  n: number;
}

/** One pair, with both comparisons and the funnel's own verdict on it. */
export interface Pair {
  a: string;
  b: string;
  /** |mean_a − mean_b|, from the unrounded means. */
  gap: number;
  floor: number;
  overFloor: boolean;
  /** z·hypot(sem_a, sem_b), from the unrounded standard errors. */
  zBound: number;
  overZ: boolean;
  /** `GET /api/runs/{id}/resolved`'s answer, not a recomputation of it. */
  resolved: boolean;
  /** True when either standard error is not a finite number, which is the one case `smeltery.funnel.resolved`
   * refuses outright: the z test cannot be made, so the pair is unresolved whatever the gap is. One recorded
   * measurement per candidate is NOT that case -- an excited-state run records a finite standard error at n = 1,
   * combined from the two molecules' own conformers, and the cut tests it like any other. */
  noSem: boolean;
}

/** `z·hypot(sem_a, sem_b)`: the width a gap has to beat to clear the z test. */
export function zBound(z: number, semA: number, semB: number): number {
  return z * Math.hypot(semA, semB);
}

/** Every pair of the measured candidates, in the order the ΔΔE table gives them, with `resolved` looked up in the
 * matrix by name. A name the matrix does not carry is `resolved: false` -- the funnel said nothing about it, which
 * is as far as this screen may go. */
export function pairsOf(
  rows: readonly Measured[],
  floor: number,
  z: number,
  resolved: { names: readonly string[]; matrix: readonly (readonly boolean[])[] } | undefined,
): Pair[] {
  const at = new Map(resolved?.names.map((n, i) => [n, i]) ?? []);
  const out: Pair[] = [];
  for (let i = 0; i < rows.length; i++) {
    for (let j = i + 1; j < rows.length; j++) {
      const a = rows[i];
      const b = rows[j];
      if (a === undefined || b === undefined) continue;
      out.push(pairOf(a, b, floor, z, resolved, at));
    }
  }
  return out;
}

function pairOf(
  a: Measured,
  b: Measured,
  floor: number,
  z: number,
  resolved: { matrix: readonly (readonly boolean[])[] } | undefined,
  at: Map<string, number>,
): Pair {
  const gap = Math.abs(a.mean - b.mean);
  const bound = zBound(z, a.sem, b.sem);
  const i = at.get(a.candidate);
  const j = at.get(b.candidate);
  const known = resolved !== undefined && i !== undefined && j !== undefined;
  return {
    a: a.candidate,
    b: b.candidate,
    gap,
    floor,
    overFloor: gap > floor,
    zBound: bound,
    overZ: gap > bound,
    resolved: known ? resolved.matrix[i]?.[j] === true : false,
    noSem: !Number.isFinite(a.sem) || !Number.isFinite(b.sem),
  };
}

/** One pair's two comparisons, by name. */
export function pairBetween(
  a: Measured,
  b: Measured,
  floor: number,
  z: number,
  resolved: { names: readonly string[]; matrix: readonly (readonly boolean[])[] } | undefined,
): Pair {
  const at = new Map(resolved?.names.map((n, i) => [n, i]) ?? []);
  return pairOf(a, b, floor, z, resolved, at);
}

/** Both comparisons in one phrase: "0.84 < floor 1.26 and < z-bound 1.02". The gap is shown to 2 dp and compared
 * unrounded, so a gap that prints as 1.26 can still read "< floor 1.26" -- which is the honest reading, since the
 * cut compares the unrounded number and both comparisons are strict. */
export function testsPhrase(p: Pair): string {
  const floor = `${p.gap.toFixed(2)} ${p.overFloor ? ">" : "<"} floor ${p.floor.toFixed(2)}`;
  const z = `${p.overZ ? ">" : "<"} z-bound ${p.zBound.toFixed(2)}`;
  if (p.noSem)
    return `${floor} and no standard error to test against: one of the two is not a finite number, which the cut
      refuses outright, so this pair is unresolved whatever the gap is`.replace(/\s+/g, " ");
  return `${floor} and ${z}`;
}

/** The whole verdict on a pair: what the funnel decided, then the two comparisons it decided on. */
export function pairVerdict(p: Pair): string {
  return `${p.resolved ? "resolved" : "not resolved"} from ${p.b}: ${testsPhrase(p)}`;
}

/** The widest gap inside one group: the largest difference between any two of its members, which is one number for
 * the whole group. Null for a group of one, which has no pair in it -- and a group of one is not a claim that its
 * member is separated from everything else, only that it is separated from a member of the group before it. */
export function widestInGroup(members: readonly Measured[], pairs: readonly Pair[]): Pair | null {
  const inside = new Set(members.map((m) => m.candidate));
  let best: Pair | null = null;
  for (const p of pairs) {
    if (!inside.has(p.a) || !inside.has(p.b)) continue;
    if (best === null || p.gap > best.gap) best = p;
  }
  return best;
}

/** Seconds as a reader counts them: "38 min 18.1 s", "8.4 s", "1 h 4 min 2 s". */
export function secondsWords(t: number): string {
  const one = (x: number) => (Math.round(x * 10) / 10).toFixed(1).replace(/\.0$/, "");
  if (t < 60) return `${one(t)} s`;
  const m = Math.floor(t / 60);
  const s = t - 60 * m;
  if (m < 60) return `${m} min ${one(s)} s`;
  const h = Math.floor(m / 60);
  return `${h} h ${m - 60 * h} min ${one(s)} s`;
}
