import { apiGet, expect, IDX, test } from "./bench";

/**
 * The trace screen's one promise, walked in a browser: a ΔΔE opens the poses behind it, a pose opens its SCFs, and
 * nothing on the way states provenance the record does not carry. Every expected value is read from the API first,
 * so a wrong number fails as a mismatch rather than as a constant in this file drifting from the record.
 */

type Dde = {
  rows: { candidate: string; mean: number; sem: number; n: number; group: number }[];
  floor: number;
  z: number;
  unit: string;
};
type PerPose = { candidate: string; pose: number; position: number; value: number; parent_value: number; paired: number }[];
type Stages = { stages: { stage: string; label: string; kind: string; takes: string[]; gives: string[] }[] };

test("a ΔΔE opens its poses, and a pose opens that pose's SCFs", async ({ page }) => {
  const run = IDX.a_resolved;
  const table = await apiGet<Dde>(page, `/api/runs/${run}/ddE`);
  const name = table.rows[0]!.candidate;
  const perPose = await apiGet<PerPose>(page, `/api/runs/${run}/per_pose`);
  const mine = perPose.filter((r) => r.candidate === name);
  expect(mine.length).toBeGreaterThan(0);

  await page.goto(`/run/${run}/trace`);
  const panel = page.getByRole("complementary");
  const heading = page.getByTestId("trace-panel-title");

  // the number is the control, and the panel's heading names what was clicked
  const cell = page.locator(`[data-candidate="${name}"] button.val`);
  await expect(cell).toHaveText(`${table.rows[0]!.mean.toFixed(2)} ± ${table.rows[0]!.sem.toFixed(2)}`);
  await cell.click();
  await expect(heading).toHaveText(`${name}: where this number comes from`);
  // and focus is on it, so a reader working by keyboard lands where the change happened
  await expect(heading).toBeFocused();

  const rows = page.getByTestId("panel-poses").locator("tbody tr");
  await expect(rows).toHaveCount(mine.length);
  for (const [i, p] of mine.entries()) {
    const cells = rows.nth(i).locator("td");
    await expect(cells.nth(0)).toHaveText(String(p.position));
    await expect(cells.nth(1)).toHaveText(String(p.pose));
    await expect(cells.nth(2)).toHaveText(p.value.toFixed(2));
    await expect(cells.nth(3)).toHaveText(p.parent_value.toFixed(2));
    await expect(cells.nth(4)).toHaveText(p.paired.toFixed(2));
  }

  // down one more: the SCFs behind one pose, read at /calcs for the position this run numbers it by
  const one = mine[0]!;
  await page.locator(`[data-pose="${one.position}"]`).click();
  await expect(heading).toHaveText(`${name}, pose ${one.position}: the computations behind it`);
  const log = await apiGet<{ file: string | null; lines: unknown[] }>(
    page,
    `/api/runs/${run}/calcs?candidate=${encodeURIComponent(name)}&pose=${one.position}`,
  );
  const shown = page.getByTestId("scf-log");
  await expect(shown).toBeVisible();
  // The fixture runs record an empty calc log, so what is asserted is that the screen says what the log holds --
  // its own count, or the sentence naming the file that holds no line for this pose -- and never a number from
  // somewhere else.
  if (log.lines.length === 0) await expect(shown).toContainText(`has no line for ${name} pose`);
  else await expect(shown.getByTestId("scf-summary")).toContainText("leg");

  // and back up again, to the ΔΔE this pose belongs to
  await panel.getByRole("button", { name: `Back to ${name}'s ΔΔE` }).click();
  await expect(heading).toHaveText(`${name}: where this number comes from`);
});

test("the verdict on a pair states the comparison it rests on", async ({ page }) => {
  const run = IDX.b_unranked;
  const table = await apiGet<Dde>(page, `/api/runs/${run}/ddE`);
  const resolved = await apiGet<{ names: string[]; matrix: boolean[][] }>(page, `/api/runs/${run}/resolved`);
  expect(table.rows.length).toBeGreaterThan(1);

  // A tied pair is the case whose wording matters most, so test one where the fixture has one. Which pairs are
  // tied is the run's own arithmetic rather than something this test may assume: asserting the fixture's shape
  // would fail when the record is re-measured, which is not what this test is about.
  const group = new Map<number, typeof table.rows>();
  for (const r of table.rows) group.set(r.group, [...(group.get(r.group) ?? []), r]);
  const tiedGroup = [...group.values()].find((rs) => rs.length > 1);
  const pair = tiedGroup ? [tiedGroup[0]!, tiedGroup[1]!] : [table.rows[0]!, table.rows[1]!];
  const tied = pair[0]!.group === pair[1]!.group;

  await page.goto(`/run/${run}/trace`);
  const row = page.locator(`[data-candidate="${pair[0]!.candidate}"]`);
  const gap = Math.abs(pair[0]!.mean - pair[1]!.mean);
  const bound = table.z * Math.hypot(pair[0]!.sem, pair[1]!.sem);
  // the verdict, then both comparisons behind it, so which of the two failed is readable
  const i = resolved.names.indexOf(pair[0]!.candidate);
  const j = resolved.names.indexOf(pair[1]!.candidate);
  await expect(row).toContainText(resolved.matrix[i]![j] ? "resolved from" : "not resolved from");
  await expect(row).toContainText(`${gap.toFixed(2)} ${gap > table.floor ? ">" : "<"} floor ${table.floor.toFixed(2)}`);
  await expect(row).toContainText(`${gap > bound ? ">" : "<"} z-bound ${bound.toFixed(2)}`);
  if (tied) await expect(row).toContainText("no order");
});

test("a stage opens what it took and gave, and no row claims it was served from the store", async ({ page }) => {
  const run = IDX.a_resolved;
  const ladder = await apiGet<Stages>(page, `/api/runs/${run}/stages`);
  const measure = ladder.stages.find((s) => s.kind === "measure")!;

  await page.goto(`/run/${run}/trace`);
  await expect(page.getByTestId("trace-ladder").locator("button.stage")).toHaveCount(ladder.stages.length);
  // the catalog's own words for what the measuring stage gives, on the row itself
  for (const g of measure.gives) await expect(page.locator(`[data-stage="${measure.stage}"]`)).toContainText(g);

  await page.locator(`[data-stage="${measure.stage}"]`).click();
  await expect(page.getByTestId("trace-panel-title")).toHaveText(`${measure.label}: what this stage did`);
  // the fixture runs were made without a stage store, so the honest answer is that their records say nothing about
  // reuse, which this screen distinguishes from a run that was offered one and found nothing in it
  await expect(page.getByTestId("reuse-no-store")).toContainText("without a stage store");
  await expect(page.getByRole("button", { name: /Recompute this stage/ })).toBeDisabled();

  // and every row says so too, rather than one row claiming more than the record holds
  for (const s of ladder.stages) {
    await expect(page.locator(`[data-stage="${s.stage}"]`)).toContainText(
      "Computed here or served from the store: not recorded",
    );
  }
});

test("the floor opens from the number the verdict rests on, with every pair against both tests", async ({ page }) => {
  const run = IDX.d_floor;
  const table = await apiGet<Dde>(page, `/api/runs/${run}/ddE`);
  const pairs = (table.rows.length * (table.rows.length - 1)) / 2;

  await page.goto(`/run/${run}/trace`);
  await page.getByTestId("open-floor").click();
  await expect(page.getByTestId("trace-panel-title")).toHaveText("The floor, and what rests on it");
  await expect(page.getByTestId("floor-pairs").locator("tbody tr")).toHaveCount(pairs);
  await expect(page.getByTestId("floor-kind")).toContainText("carries no recorded kind");
  // the fixture records a config it does not keep beside it, or none at all: either way it is named, never invented
  await expect(page.getByTestId("floor-config")).not.toContainText("[cut]");
});

test("a run with no result offers nothing to open and says that is the record's state", async ({ page }) => {
  await page.goto(`/run/${IDX.c_incomplete}/trace`);
  await expect(page.getByTestId("trace-no-result")).toContainText("not a failed read");
  await expect(page.getByTestId("trace-panel-title")).toHaveCount(0);
  await expect(page.getByTestId("trace-ladder")).toHaveCount(0);
});
