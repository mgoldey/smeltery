import { describe, expect, it } from "vitest";
import {
  pairBetween,
  pairVerdict,
  pairsOf,
  secondsWords,
  testsPhrase,
  widestInGroup,
  zBound,
  type Measured,
} from "./pairTests";

const m = (candidate: string, mean: number, sem: number, n = 7): Measured => ({ candidate, mean, sem, n });

/** `GET /api/runs/{id}/resolved`: the funnel's own answer, which this module reads and never recomputes. */
const matrix = (names: string[], resolved: [string, string][]) => ({
  names,
  matrix: names.map((a) => names.map((b) => resolved.some(([x, y]) => (x === a && y === b) || (x === b && y === a)))),
});

describe("the two comparisons a pair is judged on", () => {
  it("states both, so a pair that clears the floor and fails z says which it failed", () => {
    const p = pairBetween(m("4-Cl", -2.4, 0.6), m("4-Br", -0.9, 0.8), 1.26, 2, undefined);
    expect(p.gap).toBeCloseTo(1.5, 10);
    expect(p.overFloor).toBe(true);
    expect(p.zBound).toBeCloseTo(zBound(2, 0.6, 0.8), 10);
    expect(p.overZ).toBe(false);
    expect(testsPhrase(p)).toBe("1.50 > floor 1.26 and < z-bound 2.00");
  });

  it("compares unrounded, so a gap that prints as the floor is still below it", () => {
    // 1.2649 prints as 1.26 and is under the floor: both comparisons are strict, and the cut compares the
    // unrounded number, so the phrase has to read "<" beside two digits that look equal.
    const p = pairBetween(m("a", 0, 0.01), m("b", 1.2649, 0.01), 1.26499, 2, undefined);
    expect(testsPhrase(p)).toBe("1.26 < floor 1.26 and > z-bound 0.03");
  });

  it("takes the verdict from the funnel rather than deciding it", () => {
    const rows = [m("a", -2.4, 0.2), m("b", -0.2, 0.2)];
    // the arithmetic clears both tests, and the funnel says not resolved: the funnel wins
    const p = pairsOf(rows, 0.5, 2, matrix(["a", "b"], []))[0]!;
    expect(p.overFloor && p.overZ).toBe(true);
    expect(p.resolved).toBe(false);
    expect(pairVerdict(p)).toBe("not resolved from b: 2.20 > floor 0.50 and > z-bound 0.57");
  });

  it("reads no verdict at all when the matrix is missing, rather than inventing one", () => {
    const p = pairsOf([m("a", -2.4, 0.2), m("b", -0.2, 0.2)], 0.5, 2, undefined)[0]!;
    expect(p.resolved).toBe(false);
  });

  it("says a standard error that is not a number cannot be tested against", () => {
    // smeltery.funnel.resolved refuses a non-finite SEM outright, whatever the gap, so a z-bound of 0.00 here
    // would read as certainty the run does not have.
    const p = pairBetween(m("a", -2.4, Number.NaN, 1), m("b", 0, 0.2), 1.26, 2, undefined);
    expect(p.noSem).toBe(true);
    expect(testsPhrase(p)).toContain("no standard error to test against");
    expect(testsPhrase(p)).not.toContain("z-bound");
  });

  it("tests one recorded measurement per candidate like any other, because its SEM is a real number", () => {
    // An excited-state run records n = 1 with a finite SEM combined from the two molecules' own conformers, and the
    // cut resolves such pairs: calling n < 2 "no SEM" would have reported those as untestable.
    const p = pairBetween(m("a", -14.0, 37.2, 1), m("b", 180.0, 12.0, 1), 1.26, 2, undefined);
    expect(p.noSem).toBe(false);
    expect(testsPhrase(p)).toContain("z-bound");
  });

  it("pairs every analogue with every other, once", () => {
    const rows = [m("a", -3, 0.2), m("b", -2, 0.2), m("c", -1, 0.2)];
    expect(pairsOf(rows, 0, 2, undefined).map((p) => `${p.a}/${p.b}`)).toEqual(["a/b", "a/c", "b/c"]);
  });
});

describe("the widest gap in a group", () => {
  it("is one number for the whole group: the largest difference between any two of its members", () => {
    const rows = [m("a", -3, 0.5), m("b", -2.4, 0.5), m("c", -1.9, 0.5)];
    const all = pairsOf(rows, 1.26, 2, undefined);
    const w = widestInGroup(rows, all);
    expect(w).not.toBeNull();
    expect([w!.a, w!.b]).toEqual(["a", "c"]);
    expect(w!.gap).toBeCloseTo(1.1, 10);
  });

  it("is null for a group of one, which has no pair in it", () => {
    const rows = [m("a", -3, 0.5), m("b", -2.4, 0.5)];
    expect(widestInGroup([rows[0]!], pairsOf(rows, 1.26, 2, undefined))).toBeNull();
  });
});

describe("seconds as a reader counts them", () => {
  it("keeps a tenth under a minute and drops a trailing nought", () => {
    expect(secondsWords(8.4)).toBe("8.4 s");
    expect(secondsWords(52)).toBe("52 s");
  });

  it("breaks into minutes and hours", () => {
    expect(secondsWords(2298.1)).toBe("38 min 18.1 s");
    expect(secondsWords(3842)).toBe("1 h 4 min 2 s");
  });
});
