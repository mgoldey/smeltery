import type { Page } from "@playwright/test";
import { apiGet, expect, id, test } from "./bench";

type Root = { wavelength_nm: number; oscillator_strength: number | null; is_band: boolean };
type Spectra = {
  parent: string;
  shift_nm: number;
  target_nm: number;
  molecules: { candidate: string; conformers: Root[][]; lambda_max_nm: number; band_nm: number }[];
};
type Trace = { name?: string; x?: (number | null)[]; y?: (number | null)[] };
type Fig = { data: Trace[]; layout: { shapes?: { name?: string; x0?: number }[] } };

/** The figure as Plotly holds it in the page. */
async function rendered(page: Page): Promise<Fig> {
  const el = page.locator('[data-figure="spectrum"]');
  await expect(el.locator(".main-svg").first()).toBeVisible();
  return el.evaluate((d) => ({ data: (d as unknown as Fig).data, layout: (d as unknown as Fig).layout }));
}

const markers = (fig: Fig) =>
  fig.data.filter((t) => t.name === "computed excitation" || t.name === "read as the band").flatMap((t) => t.x ?? []);

test("an excited-state run's Results opens on its spectra, drawn from every recorded root", async ({ page }) => {
  const run = id("f_spectra");
  const want = await apiGet<Spectra>(page, `/api/runs/${run}/spectra`);
  await page.goto(`/run/${run}/results`);
  const m = want.molecules[0]!;
  const fig = await rendered(page);
  const roots = m.conformers.flat();
  expect(markers(fig).length).toBe(roots.length);
  const band = fig.data.find((t) => t.name === "read as the band");
  expect(band?.x?.[0]).toBeCloseTo(roots.find((r) => r.is_band)!.wavelength_nm, 6);
  await page.getByText(`excitations of ${m.candidate}`).click(); // folded, so the ranking is near
  await expect(page.getByRole("table", { name: `Excitations of ${m.candidate}` }).locator("tbody tr")).toHaveCount(roots.length);
  const top = async (sel: string) => (await page.locator(sel).boundingBox())!.y;
  await expect(page.locator('[data-figure="forest"] .main-svg').first()).toBeVisible();
  expect(await top('[data-figure="spectrum"]')).toBeLessThan(await top('[data-figure="forest"]'));
});

test("the calibration moves the band's mark and leaves the sticks where they were computed", async ({ page }) => {
  const run = id("f_spectra");
  const want = await apiGet<Spectra>(page, `/api/runs/${run}/spectra`);
  await page.goto(`/run/${run}/results`);
  const fig = await rendered(page);
  const m = want.molecules[0]!;
  const at = (name: string) => fig.layout.shapes?.find((s) => s.name === name)?.x0;
  expect(want.shift_nm).toBeGreaterThan(0); // the fixture's own shift, or this proves nothing
  expect(at("band")).toBeCloseTo(m.lambda_max_nm + want.shift_nm, 6);
  expect(at("target")).toBe(want.target_nm);
  expect(fig.data.find((t) => t.name === "read as the band")?.x?.[0]).toBeCloseTo(m.lambda_max_nm, 6);
  await expect(page.getByTestId("spectrum-shift")).toContainText(`+${want.shift_nm.toFixed(1)} nm`);
});

test("choosing a molecule and a line width redraws the spectrum and is kept in the URL", async ({ page }) => {
  const run = id("f_spectra");
  const want = await apiGet<Spectra>(page, `/api/runs/${run}/spectra`);
  const other = want.molecules[1]!.candidate;
  await page.goto(`/run/${run}/results`);
  const peak = async () => Math.max(...((await rendered(page)).data.find((t) => t.name === other)?.y ?? [0]).map(Number));
  await page.getByRole("button", { name: `Show the spectrum of ${other}` }).click();
  await expect.poll(peak).toBeGreaterThan(0);
  const before = await peak();
  await page.getByLabel(/Line width/).fill("0.6");
  await expect.poll(peak).toBeLessThan(before); // the same area under a wider line
  await expect(page).toHaveURL(new RegExp(`candidate=${other}.*fwhm=0.6`));
  await page.reload();
  await expect(page.getByLabel("Molecule")).toHaveValue(other);
  await expect(page.getByLabel(/Line width/)).toHaveValue("0.6");
});

test("tracing a dye shows the value the run ranked and what made it", async ({ page }) => {
  const run = id("f_spectra");
  const table = await apiGet<{ rows: { candidate: string }[] }>(page, `/api/runs/${run}/ddE`);
  const name = table.rows[0]!.candidate;
  const want = await apiGet<{ poses: { value: number }[]; digest: string }>(page, `/api/runs/${run}/lineage?candidate=${name}`);
  await page.goto(`/run/${run}/results`);
  await page.getByRole("button", { name: `Trace ${name}`, exact: true }).click();
  const panel = page.getByRole("complementary", { name: "Lineage" });
  const rows = panel.getByRole("table", { name: "Per-conformer values" }).locator("tbody tr");
  await expect(rows).toHaveCount(want.poses.length);
  await expect(rows.first().locator("td").nth(1)).toHaveText(want.poses[0]!.value.toFixed(2));
  await expect(panel.getByRole("region", { name: "Made by" })).toContainText("excited_states");
});

test("a run with no excited-state step has no spectra on its Results", async ({ page }) => {
  await page.goto(`/run/${id("a_resolved")}/results`);
  await expect(page.locator('[data-figure="matrix"] .main-svg').first()).toBeVisible(); // the run has loaded
  await expect(page.getByTestId("spectra")).toHaveCount(0);
});
