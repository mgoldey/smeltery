import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, configure, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Schemas } from "../../api/client";
import { Results } from "./Results";

configure({ asyncUtilTimeout: 10_000 });

const root = (n: number, nm: number, f: number | null, band = false): Schemas["Root"] => ({
  root: n,
  energy_eV: 1239.842 / nm,
  wavelength_nm: nm,
  oscillator_strength: f,
  is_band: band,
});

const DATA: Schemas["Spectra"] = {
  parent: "dye-a",
  method: "tda-b3lyp/def2-svp",
  rule: "lowest-energy root",
  f_bright: 0.1,
  target_nm: 520,
  shift_nm: 15.4,
  floor_nm: 31,
  line_width_eV: { default: 0.3, min: 0.05, max: 1 },
  molecules: [
    { candidate: "dye-a", conformers: [[root(1, 500, 0.8, true)]], lambda_max_nm: 500, band_nm: 515.4, target_offset_nm: 4.6 },
    {
      candidate: "dye-b",
      conformers: [[root(1, 480, 0.01), root(2, 410, 0.9, true)], [root(1, 470, null)]],
      lambda_max_nm: null,
      band_nm: null,
      target_offset_nm: null,
    },
  ],
};

const VERDICT = { state: "RESOLVED", winner: "dye-b", floor: 31, missing: [] };
const TABLE = {
  rows: [{ candidate: "dye-b", smiles: "C", mean: 3, sem: 0, n: 1, per_pose: [3], lo: 3, hi: 3, unpaired_sem: 0, group: 0, survivor: true }],
  floor: 31,
  floor_source: "tier",
  z: 2,
  keep: 1,
  unit: "nm",
  quantity: "target_offset_nm",
  verdict: VERDICT,
};

let data: Schemas["Spectra"] = DATA;
/** The run has an [excited_states] step. */
let hasSpectra = true;
/** Why the spectra cannot be read, when they cannot. */
let refused: string | null = null;
/** The page asked for the spectra at all. */
let asked = false;
/** The ddE table the page is served; a test swaps it to change what the rows record. */
let table: typeof TABLE = TABLE;

/** What the page asked the figure route for, in order. */
let drawn: { candidate: string; fwhm_eV: number }[] = [];

vi.mock("../../api/client", async (orig) => {
  const real = await orig<typeof import("../../api/client")>();
  const GET = async (path: string, init?: { params?: { query?: { candidate: string; fwhm_eV: number } } }) => {
    const ok = (d: unknown) => ({ data: d, response: new Response(null, { status: 200 }) });
    if (path === "/api/runs/{run_id}/verdict") return ok(VERDICT);
    if (path === "/api/runs/{run_id}/ddE") return ok(table);
    if (path === "/api/runs/{run_id}/attrition") return ok({ stages: [], generation: null });
    if (path === "/api/runs/{run_id}/figures/{name}") return ok({ data: [], layout: {} });
    if (path === "/api/runs/{run_id}") return ok({ survivors: ["dye-b"], unit: "nm", makes_poses: false, has_spectra: hasSpectra });
    if (path === "/api/runs/{run_id}/spectra") {
      asked = true;
      if (refused === null) return ok(data);
      return { error: { reason: refused }, response: new Response(null, { status: 409 }) };
    }
    if (path === "/api/runs/{run_id}/spectrum") {
      const { candidate, fwhm_eV } = init!.params!.query!;
      drawn.push({ candidate, fwhm_eV });
      return ok({ data: [], layout: {} });
    }
    return ok([]);
  };
  return { ...real, api: { GET } };
});

/** Plotly needs a canvas; the figure's contents are Python's and are tested there. */
vi.mock("../../components/PlotlyFigure", () => ({
  PlotlyFigure: ({ name }: { name: string }) => <div data-testid={`figure-${name}`} />,
}));

function open(at = "/run/r1/results") {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[at]}>
        <Routes>
          <Route path="/run/:runId/results" element={<Results />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("Results of an excited-state run", () => {
  beforeEach(() => {
    table = TABLE;
    data = DATA;
    hasSpectra = true;
    refused = null;
    asked = false;
    drawn = [];
  });
  afterEach(cleanup);

  it("opens on the first molecule at the API's own line width", async () => {
    open();
    await screen.findByTestId("figure-spectrum");
    expect(drawn).toEqual([{ candidate: "dye-a", fwhm_eV: 0.3 }]);
  });

  it("draws the molecule and width the URL names, and a width outside the range as the default", async () => {
    open("/run/r1/results?candidate=dye-b&fwhm=0.6");
    await screen.findByTestId("figure-spectrum");
    expect(drawn.at(-1)).toEqual({ candidate: "dye-b", fwhm_eV: 0.6 });
    cleanup();
    drawn = [];
    open("/run/r1/results?candidate=dye-b&fwhm=40");
    await screen.findByTestId("figure-spectrum");
    expect(drawn.at(-1)).toEqual({ candidate: "dye-b", fwhm_eV: 0.3 });
  });

  it("redraws for a molecule picked in the table", async () => {
    open();
    fireEvent.click(await screen.findByRole("button", { name: "Show the spectrum of dye-b" }));
    await waitFor(() => expect(drawn.at(-1)?.candidate).toBe("dye-b"));
    const table = screen.getByRole("table", { name: "Excitations of dye-b" });
    expect(table.querySelectorAll("tbody tr")).toHaveLength(3);
    expect(table.textContent).toContain("Conformer"); // two of them, so each root says whose it is
    expect(table.textContent).toContain("not given"); // a method that gives no oscillator strength is not a zero
  });

  it("says what the calibration moved and what it did not, and a missing band in words", async () => {
    open();
    expect((await screen.findByTestId("spectrum-shift")).textContent).toContain("+15.4 nm");
    expect(screen.getByRole("columnheader", { name: "Calibrated (nm)" })).toBeTruthy();
    expect(screen.getByRole("table", { name: "Bands" }).textContent).toContain("none found");
  });

  it("does not mention a calibration the run did not have", async () => {
    data = { ...DATA, shift_nm: null };
    open();
    await screen.findByTestId("figure-spectrum");
    expect(screen.queryByTestId("spectrum-shift")).toBeNull();
    expect(screen.queryByRole("columnheader", { name: "Calibrated (nm)" })).toBeNull();
  });

  it("does not tell a reader there is no SEM when a spread was recorded", async () => {
    // `funnel.resolved` tests whether the SEM is finite, not how many measurements are behind it, so one
    // measurement per candidate can still carry the unpaired spread and resolve on it. The azo-dyes run does
    // exactly that: n = 1 with a SEM of 37.19, and its pairs resolve. Saying "there is no SEM" there tells a
    // reader the verdict was reached a way it was not.
    table = { ...TABLE, rows: [{ ...TABLE.rows[0]!, n: 1, sem: 37.19, unpaired_sem: 37.19 }] };
    open();
    const said = await screen.findByTestId("single-measurement-unpaired");
    expect(said.textContent).toContain("unpaired spread");
    expect(said.textContent).toContain("as well as the floor");
    expect(screen.queryByTestId("single-measurement")).toBeNull();
  });

  it("still says the floor carries it when no spread was recorded at all", async () => {
    table = { ...TABLE, rows: [{ ...TABLE.rows[0]!, n: 1, sem: 0, unpaired_sem: 0 }] };
    open();
    const said = await screen.findByTestId("single-measurement");
    expect(said.textContent).toContain("no spread recorded");
    expect(screen.queryByTestId("single-measurement-unpaired")).toBeNull();
  });

  it("leads with the spectra and keeps the ranking under them", async () => {
    open();
    const spectra = await screen.findByTestId("spectra");
    const ranking = await screen.findByTestId("figure-forest");
    const verdict = screen.getByRole("region", { name: "Verdict" });
    const follows = (a: Element, b: Element) => (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0;
    expect(follows(verdict, spectra)).toBe(true); // what the run decided stays the first thing said
    expect(follows(spectra, ranking)).toBe(true);
  });

  it("says why the spectra cannot be read, and still shows the ranking", async () => {
    refused = "excited.jsonl does not hold this run's molecules";
    open();
    expect((await screen.findByRole("alert")).textContent).toContain("does not hold this run's molecules");
    expect(await screen.findByTestId("figure-forest")).toBeTruthy();
  });

  it("is unchanged for a run with no excited-state step, which is never asked for spectra", async () => {
    hasSpectra = false;
    open();
    await screen.findByTestId("figure-forest");
    await screen.findByRole("button", { name: "Trace dye-b" });
    expect(screen.queryByTestId("spectra")).toBeNull();
    expect(asked).toBe(false);
  });
});
