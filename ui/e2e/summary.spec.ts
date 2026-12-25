import { expect, IDX, test } from "./bench";

/**
 * The page a run opens on, against the fixture server.
 *
 * Two things here cannot be checked in a unit test: that `/run/:id` with no tab lands on this page, and that what
 * the page prints about the stages is what the API actually served rather than what a mock said.
 */

test("a run opened without a tab lands on what it is, not on its table", async ({ page }) => {
  await page.goto(`/run/${IDX.a_resolved}`);
  await expect(page).toHaveURL(new RegExp(`/run/${IDX.a_resolved}/summary$`));
  await expect(page.getByTestId("run-summary")).toBeVisible();
});

test("every stage the API served is drawn, in the order it ran", async ({ page }) => {
  // Data source: the API's own ladder for this run, not a constant in the test.
  const served = (await (await page.request.get(`/api/runs/${IDX.a_resolved}/stages`)).json()) as {
    quantity: string;
    stages: { stage: string; label: string }[];
  };
  await page.goto(`/run/${IDX.a_resolved}/summary`);
  const rows = page.getByTestId("summary-stages").locator("tbody tr");
  await expect(rows).toHaveCount(served.stages.length);
  expect(await rows.evaluateAll((trs) => trs.map((tr) => tr.getAttribute("data-stage")))).toEqual(
    served.stages.map((s) => s.stage),
  );
  for (const s of served.stages) {
    await expect(page.locator(`[data-stage="${s.stage}"]`)).toContainText(s.label);
  }
});

test("the verdict is on the page a run opens on", async ({ page }) => {
  await page.goto(`/run/${IDX.b_unranked}/summary`);
  await expect(page.getByRole("region", { name: "Verdict" })).toContainText("Does not resolve");
});

test("an incomplete run says so here rather than showing an empty summary", async ({ page }) => {
  await page.goto(`/run/${IDX.c_incomplete}/summary`);
  await expect(page.getByRole("region", { name: "Verdict" })).toContainText("Incomplete");
  // The cut's own rows are not drawn for a run that never reached its cut.
  await expect(page.getByTestId("summary-cut")).toHaveCount(0);
});
