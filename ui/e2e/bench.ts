import { test as base, expect, type Page } from "@playwright/test";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

export interface FixtureRun {
  /** The run's stable id: what a `/run/<id>` URL and every `/api/runs/<id>` route take. */
  id: string;
  /** Its position in `GET /api/runs`, for pages that offer the nth run. Never an address. */
  idx: number;
  name: string;
  path: string;
  out_dir: string;
  campaign: string;
  digest: string;
}
export interface Fixture {
  root: string;
  runs: FixtureRun[];
  study: string;
  pdb: string;
}

/** What e2e/serve_fixture.py built: the source of every expected value in these tests. */
export function fixture(): Fixture {
  const here = dirname(fileURLToPath(import.meta.url));
  return JSON.parse(readFileSync(resolve(here, ".fixture.json"), "utf8")) as Fixture;
}

/** Run POSITIONS, fixed by construction: serve_fixture.py lists runs in path order, and the names sort a < b < c.
 * Usable when tests are collected, before the server has written .fixture.json; shell.spec.ts checks them.
 *
 * A position is a deprecated run reference (B04): it still resolves, so routes.ts can use it at collection time, but
 * a test that can read .fixture.json uses `id(name)` instead -- that is what the app itself links to. */
export const IDX = { a_resolved: 0, b_unranked: 1, c_incomplete: 2, d_floor: 3, e_noposes: 4, f_spectra: 5 } as const;

/** A fixture run's stable id, from .fixture.json (so only inside a test, not at collection time). */
export function id(name: keyof typeof IDX): string {
  return run(name).id;
}

/** The pipeline serve_fixture.py makes from run a_resolved at start, for pages that only read it (axe, theme).
 * Tests that edit a pipeline make their own, so this one stays as made. */
export const PIPELINE = "e2e";

export function run(name: keyof typeof IDX): FixtureRun {
  const r = fixture().runs.find((x) => x.name === name);
  if (!r) throw new Error(`no fixture run ${name}`);
  return r;
}

/** GET an API route from inside a test and return its JSON body, failing the test on a non-2xx answer so a broken
 * route reads as that, not as a confusing mismatch further down. */
export async function apiGet<T>(page: Page, path: string): Promise<T> {
  const res = await page.request.get(path);
  expect(res.ok(), `GET ${path}: ${res.status()} ${await res.text()}`).toBe(true);
  return (await res.json()) as T;
}

/** Every test runs offline: a request to any host other than localhost is aborted, and fails the test. */
export const test = base.extend<{ noExternal: string[] }>({
  noExternal: [
    async ({ page }, use) => {
      const external: string[] = [];
      await page.route("**/*", (route) => {
        const host = new URL(route.request().url()).hostname;
        if (host === "127.0.0.1" || host === "localhost") return route.continue();
        external.push(route.request().url());
        return route.abort();
      });
      await use(external);
      expect(external, "the app requested an external origin").toEqual([]);
    },
    { auto: true },
  ],
});

export { expect };

let made = 0;

/** A fresh workspace pipeline made from run a_resolved (and, given `edit`, its text rewritten and kept), so a test
 * that edits a pipeline never sees another test's edits. Returns its name and kept text. */
export async function newPipeline(
  page: Page,
  edit?: (text: string) => string,
): Promise<{ name: string; toml: string }> {
  const name = `w-${Date.now().toString(36)}-${made++}`;
  // The fixture runs are built in code and record no config file, so a fork of one is refused unless the rebuild
  // is asked for. Asking is the honest thing here: a rebuild is what this has always been.
  const r = await page.request.post("/api/pipelines", {
    data: { name, from_run: id("a_resolved"), rebuild_from_record: true },
  });
  expect(r.status(), await r.text()).toBe(201);
  let doc = (await r.json()) as { toml: string; sha256: string };
  if (edit) {
    const put = await page.request.put(`/api/pipelines/${name}`, { data: { toml: edit(doc.toml), base_sha256: doc.sha256 } });
    expect(put.status(), await put.text()).toBe(200);
    doc = (await put.json()) as { toml: string; sha256: string };
  }
  return { name, toml: doc.toml };
}

/** Open a pipeline in the workspace on one step, and wait for the drawing. */
export async function openWorkspace(page: Page, name: string, step?: string, { unfoldToml = true } = {}) {
  await page.goto(`/pipelines/${name}?run=${id("a_resolved")}${step ? `&step=${step}` : ""}`);
  await expect(page.getByRole("navigation", { name: "Pipeline steps" }).locator("[data-step]")).toHaveCount(6);
  // The raw TOML pane is folded under "Edit as TOML" by default; most specs read it, so unfold it for them.
  if (unfoldToml) await tomlPane(page);
}

/** The raw TOML pane, unfolding "Edit as TOML" first (it is collapsed by default). */
export async function tomlPane(page: Page) {
  const fold = page.locator("details.config-edit");
  if (!(await fold.evaluate((d) => (d as HTMLDetailsElement).open))) await fold.locator("summary").click();
  return page.getByRole("textbox", { name: "Pipeline TOML" });
}

/** Replace everything in the TOML pane with `text`, as typing would. */
export async function replaceToml(page: Page, text: string) {
  const pane = await tomlPane(page);
  await pane.click();
  await page.keyboard.press("ControlOrMeta+a");
  await page.keyboard.press("Delete");
  await page.keyboard.insertText(text);
}
