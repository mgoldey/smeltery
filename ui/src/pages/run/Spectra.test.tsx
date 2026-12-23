import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, configure, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Schemas } from "../../api/client";
import { RunLayout } from "./RunLayout";
import { Spectra } from "./Spectra";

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

let data: Schemas["Spectra"] = DATA;
let hasSpectra = true;
/** What the page asked the figure route for, in order. */
let drawn: { candidate: string; fwhm_eV: number }[] = [];

vi.mock("../../api/client", async (orig) => {
  const real = await orig<typeof import("../../api/client")>();
  const GET = async (path: string, init?: { params?: { query?: { candidate: string; fwhm_eV: number } } }) => {
    const ok = (d: unknown) => ({ data: d, response: new Response(null, { status: 200 }) });
    if (path === "/api/whoami") return ok({ user: "mg", root: "/r", read_only: false });
    if (path === "/api/runs")
      return ok([{ id: "r1", path: "/r/one", campaign: "dyes", digest: "d".repeat(64), has_spectra: hasSpectra }]);
    if (path === "/api/runs/{run_id}/spectra") {
      if (hasSpectra) return ok(data);
      return { error: { reason: "this run has no excited-state step" }, response: new Response(null, { status: 409 }) };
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
vi.mock("../../components/PlotlyFigure", () => ({ PlotlyFigure: () => <div data-testid="figure" /> }));

function open(at = "/run/r1/spectra") {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[at]}>
        <Routes>
          <Route path="/run/:runId" element={<RunLayout />}>
            <Route path="spectra" element={<Spectra />} />
          </Route>
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("the Spectra page", () => {
  beforeEach(() => {
    data = DATA;
    hasSpectra = true;
    drawn = [];
  });
  afterEach(cleanup);

  it("opens on the first molecule at the API's own line width", async () => {
    open();
    await screen.findByTestId("figure");
    expect(drawn).toEqual([{ candidate: "dye-a", fwhm_eV: 0.3 }]);
    expect(screen.getByRole("link", { name: "Spectra" })).toBeTruthy();
  });

  it("draws the molecule and width the URL names, and a width outside the range as the default", async () => {
    open("/run/r1/spectra?candidate=dye-b&fwhm=0.6");
    await screen.findByTestId("figure");
    expect(drawn.at(-1)).toEqual({ candidate: "dye-b", fwhm_eV: 0.6 });
    cleanup();
    drawn = [];
    open("/run/r1/spectra?candidate=dye-b&fwhm=40");
    await screen.findByTestId("figure");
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
    await screen.findByTestId("figure");
    expect(screen.queryByTestId("spectrum-shift")).toBeNull();
    expect(screen.queryByRole("columnheader", { name: "Calibrated (nm)" })).toBeNull();
  });

  it("gives a run with no excited-state step no tab, and its address the reason", async () => {
    hasSpectra = false;
    open();
    expect((await screen.findByRole("alert")).textContent).toContain("no excited-state step");
    expect(screen.getByRole("link", { name: "Poses" })).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Spectra" })).toBeNull();
  });
});
