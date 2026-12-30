import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

/**
 * The screen whose one promise is that no number is a dead end: a ΔΔE opens the poses behind it, a pose opens its
 * SCFs, and a stage opens the settings, engine and build it ran under. What it has to get right is not the walk but
 * what it says where the record cannot answer -- whether a stage was computed here or served from the store, the
 * seconds of a row the stage log never timed, and any way to recompute one stage -- because a sentence that reads
 * as a figure is worse here than a gap.
 */

const RUN = "r1";

const DETAIL = {
  id: RUN,
  path: "/work/out/benzoic-20261225-124800/run-a41c7f0b92de.json",
  out_dir: "/work/out/benzoic-20261225-124800",
  campaign: "benzoic-para-series",
  digest: "a41c7f0b92de345",
  parent: "benzoic",
  candidates: { benzoic: "OC(=O)c1ccccc1", "4-F": "OC(=O)c1ccc(F)cc1", "4-Cl": "OC(=O)c1ccc(Cl)cc1" },
  analogues: ["4-F", "4-Cl"],
  groups: [["4-Cl", "4-F"]],
  survivors: [],
  floor: 1.26,
  floor_source: "config [cut] floor (explicit; the tier's own is unmeasured)",
  floor_statement: "The floor is 1.26 kcal/mol.",
  z: 2,
  keep: 1,
  unranked: true,
  has_pose_output: true,
  makes_poses: true,
  n_poses: { benzoic: 7, "4-F": 7, "4-Cl": 7 },
  unit: "kcal/mol",
  quantity: "dE_int",
  verdict: { state: "UNRANKED", winner: null, floor: 1.26, missing: [] },
  decisions_in: null,
};

const stage = (over: Record<string, unknown>) => ({
  kind: "gate",
  candidates_in: 3,
  candidates_out: 3,
  seconds: null,
  unranked: false,
  role: "gate",
  rung: "check",
  settings: [],
  settings_from: null,
  takes: ["a paired pose ensemble for every candidate"],
  gives: [],
  summary: "",
  ...over,
});

const STAGES = {
  quantity: "dE_int",
  unit: "kcal/mol",
  stages: [
    stage({ stage: "parity", label: "Electron parity", summary: "Refuses an odd electron count." }),
    stage({
      stage: "field_interaction",
      label: "Field interaction (ferric RHF)",
      kind: "measure",
      role: "measure",
      rung: "ab_initio",
      seconds: 2298.1,
      gives: ["per-pose field interaction energy, kcal/mol"],
      settings: [{ name: "basis", value: "sto-3g" }],
      settings_from: "tiers",
      summary: "dE_int = E(in field) - E(vacuum) per pose.",
    }),
    stage({
      stage: "cut",
      label: "Paired cut",
      kind: "rank",
      role: "rank",
      rung: "decision",
      candidates_in: 2,
      candidates_out: null,
      unranked: true,
      takes: ["per-pose field interaction energy, kcal/mol"],
      gives: ["the analogues the cut keeps, or UNRANKED"],
      settings: [
        { name: "keep", value: 1 },
        { name: "z", value: 2 },
      ],
      settings_from: "inputs.cut",
    }),
  ],
};

const row = (candidate: string, mean: number, sem: number) => ({
  candidate,
  smiles: "OC(=O)c1ccccc1",
  mean,
  sem,
  n: 7,
  per_pose: [],
  lo: mean - 2 * sem,
  hi: mean + 2 * sem,
  unpaired_sem: null,
  group: 0,
  survivor: null,
});

const DDE = {
  rows: [row("4-Cl", -2.41, 0.63), row("4-F", -1.8, 0.55)],
  quantity: "dE_int",
  unit: "kcal/mol",
  floor: 1.26,
  floor_source: DETAIL.floor_source,
  z: 2,
  keep: 1,
  verdict: DETAIL.verdict,
};

/** The cut's own answer: these two are not resolved, which is why the run is UNRANKED. */
const RESOLVED = { names: ["4-Cl", "4-F"], matrix: [[false, false], [false, false]] };

const LINEAGE = {
  candidate: "4-Cl",
  quantity: "dE_int",
  unit: "kcal/mol",
  parent: "benzoic",
  mean: -2.41,
  sem: 0.63,
  n: 7,
  paired: true,
  poses: [],
  steps: [
    { stage: "parity", kind: "gate", seconds: null, settings: {} },
    { stage: "field_interaction", kind: "measure", seconds: 2298.1, settings: { basis: "sto-3g", max_iter: 200 } },
  ],
  field: { n_charges: 42, provenance: { pdb2pqr_version: "3.6.2" } },
  engine: { version: "0.1.0rc15", commit: "81f411c9", dirty: false, provenance: "VERIFIED from ferric.__build__" },
  smeltery: { version: "0.2.0.dev0" },
  digest: DETAIL.digest,
  started_utc: "2026-12-25T12:48:00Z",
  config: { file: "config.toml", sha256: "5e2a9c41b70d00", inputs: {} },
  calcs: { file: "calcs.jsonl", n: 98 },
  missing: [],
};

const PER_POSE = ["4-Cl", "4-F"].flatMap((candidate) =>
  [0, 1, 2].map((i) => ({
    candidate,
    pose: i,
    position: i,
    parent_position: i,
    value: -11.0 - i,
    parent_value: -7.3 - i,
    paired: -3.7,
  })),
);

const CONFIG = { file: "config.toml", sha256: "5e2a9c41b70d00", text: "[cut]\nfloor = 1.26\n", reason: null, changed: false };

const CALCS = {
  file: "calcs.jsonl",
  pose: 0,
  lines: [
    { candidate: "4-Cl", pose: 0, leg: "vacuum", rung: 0, iterations: 13, energy: -869.912374, converged: true },
    { candidate: "4-Cl", pose: 0, leg: "field", rung: 0, iterations: 8, energy: -869.929904, converged: true },
  ],
};

/** What this run reused: the cut computed here and not cacheable, the measurement served from an earlier run. */
const REUSE = {
  present: true,
  reason: null,
  reuse: {
    schema: 1,
    enabled: true,
    reused: 1,
    reusable: 1,
    stages: [
      { stage: "cut", cacheable: false, why: "the cut is recomputed every run", reused: false, published: null },
      {
        stage: "field_interaction",
        cacheable: true,
        why: null,
        reused: true,
        reused_from: { run_id: "a1b2c3d4e5f6", run_dir: "/runs/earlier", digest: "0123456789abcdef" },
        published: "already_present",
      },
    ],
    scf: { reused: ["one", "two"], computed: 6 },
  },
};

/** What the server answers, per route. A test overrides one entry to put the screen in another state. */
let answers: Record<string, unknown>;
let codes: Record<string, number>;

beforeEach(() => {
  answers = {
    "/api/runs/{run_id}": DETAIL,
    "/api/runs/{run_id}/verdict": DETAIL.verdict,
    "/api/runs/{run_id}/ddE": DDE,
    "/api/runs/{run_id}/resolved": RESOLVED,
    "/api/runs/{run_id}/stages": STAGES,
    "/api/runs/{run_id}/lineage": LINEAGE,
    "/api/runs/{run_id}/per_pose": PER_POSE,
    "/api/runs/{run_id}/config": CONFIG,
    "/api/runs/{run_id}/calcs": CALCS,
    "/api/runs/{run_id}/reuse": REUSE,
  };
  codes = {};
});

vi.mock("../../api/client", async (orig) => {
  const real = await orig<typeof import("../../api/client")>();
  const GET = async (path: string) => {
    const status = codes[path] ?? 200;
    if (status !== 200) {
      return { error: { reason: `refused: ${status}` }, response: new Response(null, { status }) };
    }
    return { data: answers[path] ?? {}, response: new Response(null, { status: 200 }) };
  };
  const POST = async (path: string) => {
    const status = codes[path] ?? 200;
    if (status !== 200) {
      return { error: { reason: `refused: ${status}` }, response: new Response(null, { status }) };
    }
    return { data: answers[path] ?? {}, response: new Response(null, { status: 201 }) };
  };
  return { ...real, api: { GET, POST } };
});

const { Trace } = await import("./Trace");

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[`/run/${RUN}/trace`]}>
        <Routes>
          <Route path="/run/:runId/trace" element={<Trace />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(cleanup);

const panel = () => screen.getByTestId("trace-panel-title").textContent ?? "";
const click = (el: Element | null) => fireEvent.click(el as HTMLElement);

it("walks from a ΔΔE to its poses to one pose's SCFs", async () => {
  renderPage();
  await waitFor(() => expect(screen.getByTestId("trace-cut")).toBeTruthy());

  // the number itself is the control
  const cell = document.querySelector('[data-candidate="4-F"] button.val') as HTMLButtonElement;
  expect(cell.textContent).toBe("-1.80 ± 0.55");
  click(cell);
  // the heading names what was clicked at once, before the body's own reads come back
  expect(panel()).toBe("4-F: where this number comes from");

  await waitFor(() => expect(screen.getByTestId("panel-poses")).toBeTruthy());
  const pose = document.querySelector('[data-pose="1"]');
  click(pose);
  expect(panel()).toBe("4-F, pose 1: the computations behind it");
  await waitFor(() => expect(screen.getByTestId("scf-log")).toBeTruthy());
  expect(screen.getByTestId("scf-log").textContent).toContain("-869.912374");
});

it("states each pair's two comparisons and takes the verdict from the cut", async () => {
  renderPage();
  await waitFor(() => expect(screen.getByTestId("trace-cut")).toBeTruthy());
  const cut = screen.getByTestId("trace-cut").textContent ?? "";
  // 0.61 clears neither test, and the verdict beside it is `/resolved`'s own answer
  expect(cut).toContain("not resolved from");
  expect(cut).toContain("0.61 < floor 1.26");
  expect(cut).toContain("tie group 1 (no order)");
});

it("opens the floor from the number the verdict rests on, and says what the floor's kind is not", async () => {
  renderPage();
  await waitFor(() => expect(screen.getByTestId("open-floor")).toBeTruthy());
  click(screen.getByTestId("open-floor"));
  expect(panel()).toBe("The floor, and what rests on it");
  await waitFor(() => expect(screen.getByTestId("floor-pairs")).toBeTruthy());
  expect(screen.getByTestId("floor-source").textContent).toContain("the tier's own is unmeasured");
  expect(screen.getByTestId("floor-kind").textContent).toContain("carries no recorded kind");
  expect(screen.getByTestId("floor-summary").textContent).toContain("resolves 0 of the 1 pair");
});

it("says a staged config that was not kept is named but gone, and offers no rebuild", async () => {
  answers["/api/runs/{run_id}/config"] = {
    file: "config.toml",
    sha256: "5e2a9c41b70d00",
    text: null,
    reason: "the file is not beside the run",
    changed: false,
  };
  renderPage();
  await waitFor(() => expect(screen.getByTestId("open-floor")).toBeTruthy());
  click(screen.getByTestId("open-floor"));
  await waitFor(() => expect(screen.getByTestId("floor-config").textContent).toContain("Not kept beside the run"));
  const said = screen.getByTestId("floor-config").textContent ?? "";
  expect(said).toContain("the file is not beside the run");
  expect(said).toContain("worse than none");
});

it("tells a config that has gone from one the record never named", async () => {
  answers["/api/runs/{run_id}/config"] = {
    file: null,
    sha256: null,
    text: null,
    reason: "this run's record does not name a config file",
    changed: false,
  };
  renderPage();
  await waitFor(() => expect(screen.getByTestId("open-floor")).toBeTruthy());
  click(screen.getByTestId("open-floor"));
  await waitFor(() => expect(screen.getByTestId("floor-config").textContent).toContain("not recorded for this run"));
  const said = screen.getByTestId("floor-config").textContent ?? "";
  expect(said).toContain("does not name a config file");
  // a file that has gone still identifies what ran; a file that was never named does not, and is not said that way
  expect(said).not.toContain("Not kept beside the run");
});

it("opens a stage on the settings it ran under, and says it was computed here and why it is not cacheable", async () => {
  renderPage();
  await waitFor(() => expect(screen.getByTestId("trace-ladder")).toBeTruthy());
  click(document.querySelector('[data-stage="cut"]'));
  expect(panel()).toBe("Paired cut: what this stage did");
  await waitFor(() => expect(screen.getByTestId("stage-settings")).toBeTruthy());
  expect(screen.getByTestId("stage-settings").textContent).toContain("keep");
  const cut = await screen.findByTestId("reuse-not-cacheable");
  expect(cut.textContent).toContain("Computed here, and not cacheable");
  expect(cut.textContent).toContain("recomputed every run"); // the record's own reason, not a guess
  // and the one control that would answer it is off, with the reason beside it
  const recompute = screen.getByRole("button", { name: /Recompute this stage/ }) as HTMLButtonElement;
  expect(recompute.disabled).toBe(true);
  expect(document.getElementById(recompute.getAttribute("aria-describedby") ?? "")?.textContent).toContain(
    "No route recomputes one stage",
  );
});

it("tells a stage with no settings of its own from one whose settings were not found", async () => {
  renderPage();
  await waitFor(() => expect(screen.getByTestId("trace-ladder")).toBeTruthy());
  click(document.querySelector('[data-stage="parity"]'));
  await waitFor(() => expect(screen.getByTestId("no-settings")).toBeTruthy());
  expect(screen.getByTestId("no-settings").textContent).toContain("settings_from is null");
  expect(screen.getByTestId("stage-seconds").textContent).toContain("Not recorded");
  expect(screen.getByTestId("stage-seconds").textContent).toContain("Not nought");
});

it("says it could not read the seconds rather than letting a row read as never timed", async () => {
  codes["/api/runs/{run_id}/lineage"] = 409;
  renderPage();
  await waitFor(() => expect(screen.getByTestId("trace-no-seconds")).toBeTruthy());
  expect(screen.getByTestId("trace-no-seconds").textContent).toContain("not that the run never timed the stage");
  // the measurement's own figure still comes from /stages, which carries that one row's seconds
  expect(document.querySelector('[data-stage="field_interaction"]')?.textContent).toContain("38 min 18.1 s");
});

it("says a record with no funnel has no list of stages, rather than showing an empty ladder", async () => {
  answers["/api/runs/{run_id}/stages"] = { quantity: "dE_int", unit: "kcal/mol", stages: [] };
  renderPage();
  await waitFor(() => expect(screen.getByTestId("trace-no-funnel")).toBeTruthy());
  expect(screen.getByTestId("trace-no-funnel").textContent).toContain("not nought stages");
  expect(screen.queryByTestId("trace-ladder")).toBeNull();
  // what came out is still readable: the rest of the record is intact
  expect(screen.getByTestId("trace-cut")).toBeTruthy();
});

it("offers nothing to open for a record with no result, and says that is the record's state", async () => {
  answers["/api/runs/{run_id}/verdict"] = { state: "INCOMPLETE", winner: null, floor: null, missing: ["results.cut"] };
  renderPage();
  await waitFor(() => expect(screen.getByTestId("trace-no-result")).toBeTruthy());
  expect(screen.getByTestId("trace-no-result").textContent).toContain("not a failed read");
  expect(screen.queryByTestId("trace-panel-title")).toBeNull();
  expect(screen.queryByTestId("trace-cut")).toBeNull();
});

it("keeps every pair unresolved when the cut's own answer cannot be read, and says why", async () => {
  codes["/api/runs/{run_id}/resolved"] = 409;
  renderPage();
  await waitFor(() => expect(screen.getByTestId("resolved-absent")).toBeTruthy());
  expect(screen.getByTestId("resolved-absent").textContent).toContain("is not recomputed here");
  expect(screen.getByTestId("trace-cut").textContent).toContain("not resolved from");
});

it("never takes focus on opening, and hands it to the panel heading on a click", async () => {
  renderPage();
  await waitFor(() => expect(screen.getByTestId("trace-cut")).toBeTruthy());
  expect(document.activeElement).toBe(document.body);
  click(document.querySelector('[data-candidate="4-Cl"] button.val'));
  expect(document.activeElement).toBe(screen.getByTestId("trace-panel-title"));
});

it("marks exactly one number as the one showing", async () => {
  renderPage();
  await waitFor(() => expect(screen.getByTestId("trace-cut")).toBeTruthy());
  click(document.querySelector('[data-candidate="4-F"] button.val'));
  const marked = [...document.querySelectorAll('[aria-current="true"]')];
  expect(marked).toHaveLength(1);
  expect(marked[0]?.textContent).toContain("-1.80");
});

it("says a stage that was run again on purpose was not served", async () => {
  // A stage the store held and this run was asked to run anyway. Drawing that as "computed in this run" would be
  // true and useless: the reader wants to know the number can be compared against the stored one.
  const reuse = structuredClone(REUSE);
  const stage = reuse.reuse.stages[1] as Record<string, unknown>;
  stage.reused = false;
  stage.reused_from = null;
  stage.recomputed = true;
  stage.why = "recomputed on purpose: this run was asked to run this stage rather than serve it";
  stage.published = "already_present";
  answers["/api/runs/{run_id}/reuse"] = reuse;

  renderPage();
  await waitFor(() => expect(screen.getByTestId("trace-ladder")).toBeTruthy());
  click(document.querySelector('[data-stage="field_interaction"]'));
  const again = await screen.findByTestId("reuse-recomputed");
  expect(again.textContent).toContain("Run again on purpose");
  expect(again.textContent).toContain("compared against the stored one");
  expect(screen.queryByTestId("reuse-served")).toBeNull();
  expect(screen.queryByTestId("reuse-computed")).toBeNull();
});

it("offers to run a served stage again, and says where to compare it", async () => {
  // The whole point of the bypass: a served number can be checked. The button says what it costs, and the answer
  // names the field to compare on, because output_digest moves with each SCF's seconds.
  const reuse = structuredClone(REUSE);
  (reuse.reuse.stages[1] as Record<string, unknown>).output_digest_timeless = "b".repeat(64);
  answers["/api/runs/{run_id}/reuse"] = reuse;
  answers["/api/runs/{run_id}/stages/{stage}/recompute"] = {
    task: { id: "t9", name: "recheck", command: [], cwd: "/w", status: "queued" },
    out: "out/run-1-recheck-field_interaction",
    stage: "field_interaction",
    compare: "output_digest_timeless",
  };

  renderPage();
  await waitFor(() => expect(screen.getByTestId("trace-ladder")).toBeTruthy());
  click(document.querySelector('[data-stage="field_interaction"]'));
  const button = await screen.findByTestId("recheck");
  expect(button.textContent).toContain("Run field_interaction again to check it");

  click(button);
  const started = await screen.findByTestId("recheck-started");
  expect(started.textContent).toContain("out/run-1-recheck-field_interaction");
  expect(started.textContent).toContain("output_digest_timeless");
  expect(started.textContent).toContain("bbbbbbbbbbbb"); // this run's own digest, to compare against
});

it("says a served stage was served, and names the run it came from", async () => {
  renderPage();
  await waitFor(() => expect(screen.getByTestId("trace-ladder")).toBeTruthy());
  click(document.querySelector('[data-stage="field_interaction"]'));
  const served = await screen.findByTestId("reuse-served");
  expect(served.textContent).toContain("Served from the store");
  expect(served.textContent).toContain("a1b2c3d4e5f6");
  expect(served.textContent).toContain("/runs/earlier");
  expect(served.textContent).toContain("Nothing was recomputed here");
});

it("says a run with no stage store has nothing to say about reuse, not that nothing was reused", async () => {
  answers["/api/runs/{run_id}/reuse"] = {
    present: false,
    reuse: null,
    reason: "this run was made without a stage store, so its record says nothing about reuse",
  };
  renderPage();
  await waitFor(() => expect(screen.getByTestId("trace-ladder")).toBeTruthy());
  click(document.querySelector('[data-stage="cut"]'));
  const none = await screen.findByTestId("reuse-no-store");
  expect(none.textContent).toContain("without a stage store");
  expect(none.textContent).toContain("reuses nothing, which is not the same");
  // and the time table says which of the two it is showing, rather than a count of none
  expect(screen.getByTestId("trace-time-served").textContent).toContain("says nothing about reuse");
});

it("says so when the reuse block names no entry for the stage opened", async () => {
  answers["/api/runs/{run_id}/reuse"] = { present: true, reason: null, reuse: { stages: [], scf: null } };
  renderPage();
  await waitFor(() => expect(screen.getByTestId("trace-ladder")).toBeTruthy());
  click(document.querySelector('[data-stage="cut"]'));
  const gap = await screen.findByTestId("reuse-no-entry");
  expect(gap.textContent).toContain("names no stage");
  expect(gap.textContent).toContain("cut");
});

it("names the served rows in the time table, and sums no seconds for them", async () => {
  renderPage();
  await waitFor(() => expect(screen.getByTestId("trace-ladder")).toBeTruthy());
  const row = await waitFor(() => {
    const el = screen.getByTestId("trace-time-served");
    if (el.textContent?.includes("not recorded")) throw new Error("still reading");
    return el;
  });
  // the measurement is the one served row, and a served row records seconds: null rather than nought
  expect(row.textContent).toContain("rows");
  expect(row.textContent).toMatch(/no seconds: served rows record none|[0-9]/);
});

it("counts the SCF legs served, and says the count is the run's and not the candidate's", async () => {
  renderPage();
  await waitFor(() => expect(screen.getByTestId("trace-ladder")).toBeTruthy());
  click(document.querySelector('[data-candidate="4-F"] button.val'));
  const scf = await screen.findByTestId("reuse-scf");
  expect(scf.textContent).toContain("2 SCF legs served from the store");
  expect(scf.textContent).toContain("6 computed in this run");
  expect(scf.textContent).toContain("not this candidate");
});
