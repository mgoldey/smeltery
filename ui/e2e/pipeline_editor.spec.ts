import type { Page } from "@playwright/test";
import { expect, newPipeline, test } from "./bench";

/**
 * The pipeline editor screen: choosing a place, the verdicts that follow from it, placing a block, and settling the
 * constraint conflict the placed block raises with the pinned core above it.
 *
 * Data source: a fresh pipeline made from the fixture run a_resolved (paired poses, a pocket, the field-clash gate,
 * the RHF measurement and the cut). The places are read back from the ladder route rather than hard-coded, so the
 * test names the same place the screen does.
 */

type Place = { id: string; name: string; after: string | null; before: string | null };

async function places(page: Page, name: string): Promise<Place[]> {
  const doc = await (await page.request.get(`/api/pipelines/${name}`)).json();
  const res = await page.request.post("/api/pipelines/ladder", { data: { toml: doc.toml } });
  expect(res.ok(), await res.text()).toBe(true);
  return ((await res.json()) as { places: Place[] }).places;
}

test("a place is chosen, blocks are judged against it, and one is placed there", async ({ page }) => {
  const { name } = await newPipeline(page);
  const all = await places(page, name);
  const beforeMeasure = all.find((p) => p.before === "field_interaction")!;
  const top = all.find((p) => p.after === null)!;

  await page.goto(`/pipelines/${name}/editor`);
  await expect(page.getByTestId("ladder")).toBeVisible();

  // Nothing chosen: no verdict is shown, because a verdict is about a place.
  await expect(page.getByTestId("palette-lede")).toContainText("Choose a place in the ladder");
  await expect(page.getByTestId("verdict-forcefield")).toHaveCount(0);

  // The places are one radio group, reachable from the keyboard and named for where each sits.
  const group = page.getByRole("radiogroup", { name: "Insertion point" });
  await expect(group.getByRole("radio")).toHaveCount(all.length);
  await group.getByRole("radio", { name: beforeMeasure.name }).check();
  await expect(page.getByTestId("palette-lede")).toContainText(beforeMeasure.name);
  await expect(page.getByTestId("verdict-forcefield")).toHaveText(`Fits ${beforeMeasure.name}.`);

  // The same block, a different place: the verdict changes and says where the funnel would run it instead.
  await group.getByRole("radio", { name: top.name }).check();
  await expect(page.getByTestId("verdict-forcefield")).toContainText(`Does not fit ${top.name}`);
  await expect(page.getByTestId("verdict-forcefield")).toContainText("the funnel runs this after");
  await expect(page.getByTestId("place-forcefield")).toHaveCount(0);

  // Place it where it fits.
  await group.getByRole("radio", { name: beforeMeasure.name }).check();
  await page.getByTestId("place-forcefield").click();
  await expect(page.locator('.ladder [data-block="forcefield"]')).toBeVisible();
  await expect(page.getByTestId("verdict-forcefield")).toContainText("it is already in this run");
});

test("the strain block states its conflict with the pinned core, and the other outcome can be put in force", async ({
  page,
}) => {
  const { name } = await newPipeline(page);
  const all = await places(page, name);
  const beforeMeasure = all.find((p) => p.before === "field_interaction")!;

  await page.goto(`/pipelines/${name}/editor?at=${encodeURIComponent(beforeMeasure.id)}`);
  await page.getByTestId("place-forcefield").click();

  const conflict = page.getByTestId("conflict-forcefield");
  await expect(conflict).toContainText("pinned the common core");
  const outcomes = page.getByRole("radiogroup", { name: "How this constraint is handled" });
  const pinned = outcomes.getByRole("radio", { name: /Keep every mapped atom/ });
  const relaxed = outcomes.getByRole("radio", { name: /Relax the atoms/ });
  await expect(pinned).toBeChecked();
  await expect(relaxed).not.toBeChecked();

  await relaxed.check();
  await expect(relaxed).toBeChecked();
  await expect(pinned).not.toBeChecked();

  // The inspector says how it stands for the selected block, in the same words.
  await page.locator('.ladder [data-block="forcefield"] .block-head').click();
  await expect(page.getByTestId("inspector-conflict")).toContainText("In force: Relax the atoms");

  // And the draft carries the knob the outcome names.
  await page.getByTestId("keep").click();
  await expect(page.getByTestId("keep")).toHaveText("Nothing to keep");
  const doc = await (await page.request.get(`/api/pipelines/${name}`)).json();
  expect(doc.toml).toContain("relax_unmapped = true");
});

test("the inspector names the engine and labels every count it took from an earlier run", async ({ page }) => {
  const { name } = await newPipeline(page);
  await page.goto(`/pipelines/${name}/editor?block=field_interaction`);
  const inspector = page.getByTestId("inspector");
  await expect(inspector.locator('[data-fact="engine"]')).toHaveText("ferric");
  await expect(inspector.locator('[data-fact="task"]')).toContainText("in the field and in vacuum");
  await expect(page.getByTestId("reuse-label")).toHaveText("(kept config)");
  await expect(page.getByTestId("inspector-reuse")).toContainText("stages would start from an earlier result");
});

test("a run whose config was not kept offers the rebuild rather than a dead end", async ({ page }) => {
  // The refusal says a rebuild is possible. Saying that with nowhere to ask would be worse than not saying it, so
  // the button appears on the refusal itself and asks for the rebuild the run's record can still support.
  await page.goto("/bench");
  const name = `rb-${Date.now().toString(36)}`;
  // The home screen has two forms with a "Pipeline name" field; this is the one that forks from a finished run.
  const form = page.locator('[data-way="from-run"]');
  await form.getByLabel("Pipeline name").fill(name);
  await form.getByLabel("Start from run").selectOption({ index: 1 });
  await form.getByRole("button", { name: "New pipeline", exact: true }).click();

  const rebuild = form.getByRole("button", { name: "Rebuild it from the record" });
  await expect(rebuild).toBeVisible();
  await expect(form.locator(".field-error")).toContainText("cannot be copied");
  await rebuild.click();
  await expect(page).toHaveURL(new RegExp(`/pipelines/${name}`));
});
