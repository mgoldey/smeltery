import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";

/**
 * The page a run opens on. What it has to get right is not layout but honesty about three distinctions the record
 * makes and nothing drew: a stage that records no settings against one whose settings were not found, an unranked
 * cut against a cut that passed nobody, and a tier's own recorded settings against what the config asked for.
 */

const RUN = "r1";

const DETAIL = {
  id: RUN,
  path: "/work/out/halogens-20261224-101500/run-abc123def456.json",
  out_dir: "/work/out/halogens-20261224-101500",
  campaign: "halogens",
  digest: "abc123def456789",
  parent: "benzoic",
  candidates: { benzoic: "OC(=O)c1ccccc1", "4-F": "OC(=O)c1ccc(F)cc1" },
  analogues: ["4-F"],
  groups: [["4-F"]],
  survivors: ["4-F"],
  floor: 0.5,
  floor_source: "config [cut] floor",
  floor_statement: "The floor is 0.5 kcal/mol.",
  z: 2,
  keep: 1,
  unranked: false,
  has_pose_output: true,
  makes_poses: true,
  n_poses: { benzoic: 6, "4-F": 6 },
  unit: "kcal/mol",
  quantity: "dE_int",
  verdict: { state: "RESOLVED", winner: "4-F", floor: 0.5, missing: [] },
  decisions_in: null,
};

const STAGES = {
  quantity: "dE_int",
  unit: "kcal/mol",
  stages: [
    {
      stage: "poses",
      label: "Paired poses",
      kind: "pair",
      candidates_in: 2,
      candidates_out: 2,
      seconds: null,
      unranked: false,
      role: "pair",
      rung: "geometry",
      settings: [{ name: "n_poses", value: 6 }],
      settings_from: "tiers",
    },
    {
      stage: "parity",
      label: "Electron parity",
      kind: "gate",
      candidates_in: 2,
      candidates_out: 2,
      seconds: null,
      unranked: false,
      role: "gate",
      rung: "check",
      settings: [],
      settings_from: null,
    },
    {
      stage: "field_interaction",
      label: "Field interaction (ferric RHF)",
      kind: "measure",
      candidates_in: 2,
      candidates_out: 2,
      seconds: 12.3,
      unranked: false,
      role: "measure",
      rung: "ab_initio",
      settings: [{ name: "basis", value: "sto-3g" }],
      settings_from: "tiers",
    },
    {
      stage: "cut",
      label: "Paired cut",
      kind: "rank",
      candidates_in: 1,
      candidates_out: null,
      seconds: null,
      unranked: true,
      role: "rank",
      rung: "decision",
      settings: [
        { name: "keep", value: 1 },
        { name: "z", value: 2 },
      ],
      settings_from: "inputs.cut",
    },
  ],
};

const DDE = {
  rows: [
    {
      candidate: "4-F",
      smiles: "OC(=O)c1ccc(F)cc1",
      mean: -1.81,
      sem: 0.42,
      n: 6,
      per_pose: [],
      lo: -2.6,
      hi: -1.0,
      unpaired_sem: null,
      group: 0,
      survivor: true,
    },
  ],
  quantity: "dE_int",
  unit: "kcal/mol",
  floor: 0.5,
  floor_source: "config [cut] floor",
  z: 2,
  keep: 1,
  verdict: DETAIL.verdict,
};

vi.mock("../../api/client", async (orig) => {
  const real = await orig<typeof import("../../api/client")>();
  const GET = async (path: string) => {
    const data =
      path === "/api/runs/{run_id}"
        ? DETAIL
        : path === "/api/runs/{run_id}/stages"
          ? STAGES
          : path === "/api/runs/{run_id}/verdict"
            ? DETAIL.verdict
            : path === "/api/runs/{run_id}/ddE"
              ? DDE
              : {};
    return { data, response: new Response(null, { status: 200 }) };
  };
  return { ...real, api: { GET } };
});

const { Summary } = await import("./Summary");

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[`/run/${RUN}/summary`]}>
        <Routes>
          <Route path="/run/:runId/summary" element={<Summary />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(cleanup);

function stageRow(stage: string): HTMLElement {
  const tr = document.querySelector(`[data-stage="${stage}"]`);
  if (!tr) throw new Error(`no row for ${stage}`);
  return tr as HTMLElement;
}

it("opens by saying what the run is, not by showing its table", async () => {
  renderPage();
  await waitFor(() => expect(screen.getByTestId("summary-lede")).toBeTruthy());
  const lede = screen.getByTestId("summary-lede").textContent ?? "";
  expect(lede).toContain("1 analogue of");
  expect(lede).toContain("benzoic");
  // the run directory, not the digest alone: two rounds of one campaign are told apart by where they went
  expect(lede).toContain("halogens-20261224-101500");
});

it("states what it was asked, including the floor and its source", async () => {
  renderPage();
  await waitFor(() => expect(screen.getByTestId("summary-asked")).toBeTruthy());
  const asked = screen.getByTestId("summary-asked").textContent ?? "";
  expect(asked).toContain("keep 1 at z = 2");
  expect(asked).toContain("config [cut] floor");
  // what produced the number, named by the stage that produced it
  expect(asked).toContain("Field interaction (ferric RHF)");
});

it("shows each stage with the settings it ran under", async () => {
  renderPage();
  await waitFor(() => expect(screen.getByTestId("summary-stages")).toBeTruthy());
  const scf = stageRow("field_interaction").textContent ?? "";
  expect(scf).toContain("basis");
  expect(scf).toContain("sto-3g");
  expect(scf).toContain("produced dE_int");
  expect(scf).toContain("12.3 s");
});

it("tells a stage with no settings of its own from one whose settings were not found", async () => {
  renderPage();
  await waitFor(() => expect(screen.getByTestId("summary-stages")).toBeTruthy());
  expect(stageRow("parity").textContent).toContain("no settings of its own");
});

it("says an unranked cut ranked nobody rather than printing a zero", async () => {
  renderPage();
  await waitFor(() => expect(screen.getByTestId("summary-stages")).toBeTruthy());
  expect(stageRow("cut").textContent).toContain("none ranked");
  expect(stageRow("poses").textContent).toContain("2 through");
});

it("shows the cut's own rows and sends the reader to the full result", async () => {
  renderPage();
  await waitFor(() => expect(screen.getByTestId("summary-cut")).toBeTruthy());
  const cut = screen.getByTestId("summary-cut").textContent ?? "";
  expect(cut).toContain("4-F");
  expect(cut).toContain("-1.81 ± 0.42");
  expect(screen.getByText("Open the full result").getAttribute("href")).toBe(`/run/${RUN}/results`);
});
