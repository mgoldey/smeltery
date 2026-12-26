/**
 * The app's shared reads: one key and one fetcher per route, so two pages asking for the same thing share a cache
 * entry and an invalidation of that key reaches both. Call sites spread a factory into `useQuery` and add their own
 * `enabled`, `refetchInterval` and the like.
 *
 * The keys are the ones the app has always used; mutations invalidate them by prefix (`["runs"]`, `["proposals"]`,
 * `["comments", id]`, `["tasks"]`), so changing one silently stops a page from refreshing.
 */
import { queryOptions, useQuery } from "@tanstack/react-query";
import { api, runByRef, unwrap } from "./client";

type Theme = "light" | "dark";

/** `GET /api/runs`, the run store's listing. */
export const runsQuery = () => queryOptions({ queryKey: ["runs"], queryFn: () => unwrap(api.GET("/api/runs")) });

/** `GET /api/runs/{id}`. A null id keeps its own key and is meant to be paired with `enabled: false`. */
export const runQuery = (id: string | null) =>
  queryOptions({
    queryKey: ["run", id],
    queryFn: () => unwrap(api.GET("/api/runs/{run_id}", { params: { path: { run_id: id ?? "" } } })),
  });

export const verdictQuery = (id: string) =>
  queryOptions({
    queryKey: ["verdict", id],
    queryFn: () => unwrap(api.GET("/api/runs/{run_id}/verdict", { params: { path: { run_id: id } } })),
  });

export const ddeQuery = (id: string) =>
  queryOptions({
    queryKey: ["ddE", id],
    queryFn: () => unwrap(api.GET("/api/runs/{run_id}/ddE", { params: { path: { run_id: id } } })),
  });

/** One of a run's Plotly figures, drawn for the page's colour scheme. */
export const figureQuery = (id: string, name: string, theme: Theme) =>
  queryOptions({
    queryKey: ["figure", id, name, theme],
    queryFn: () =>
      unwrap(api.GET("/api/runs/{run_id}/figures/{name}", { params: { path: { run_id: id, name }, query: { theme } } })),
  });

/** Every excitation an `[excited_states]` run recorded; a 409 for a run without that step. */
export const spectraQuery = (id: string) =>
  queryOptions({
    queryKey: ["spectra", id],
    queryFn: () => unwrap(api.GET("/api/runs/{run_id}/spectra", { params: { path: { run_id: id } } })),
  });

/** One molecule's spectrum, drawn with lines `fwhm` eV wide for the page's colour scheme. */
export const spectrumQuery = (id: string, candidate: string, fwhm: number, theme: Theme) =>
  queryOptions({
    queryKey: ["spectrum", id, candidate, fwhm, theme],
    queryFn: () =>
      unwrap(
        api.GET("/api/runs/{run_id}/spectrum", {
          params: { path: { run_id: id }, query: { candidate, fwhm_eV: fwhm, theme } },
        }),
      ),
  });

export const perPoseQuery = (id: string) =>
  queryOptions({
    queryKey: ["per_pose", id],
    queryFn: () => unwrap(api.GET("/api/runs/{run_id}/per_pose", { params: { path: { run_id: id } } })),
  });

/**
 * What this run reused and what it stored, as its record holds it: `stages` with each entry's provenance, and the
 * `scf` sub-block. `present` is false for a run made without a stage store, which is not the same as a run that
 * reused nothing, so a screen must say which rather than drawing both as zero.
 */
export const reuseQuery = (id: string) =>
  queryOptions({
    queryKey: ["reuse", id],
    queryFn: () => unwrap(api.GET("/api/runs/{run_id}/reuse", { params: { path: { run_id: id } } })),
  });

/**
 * What differs between two runs' configs: the settings as dotted keys with each run's value, and the text diff
 * with its comments and unchanged lines. `changed` is null when either config will not parse and `lines` null when
 * either text is missing, so a screen says it could not read them rather than drawing "no differences".
 */
export const configDiffQuery = (a: string, b: string) =>
  queryOptions({
    queryKey: ["config-diff", a, b],
    queryFn: () => unwrap(api.GET("/api/compare/config", { params: { query: { a, b } } })),
  });

/** Which pairs the cut resolved, as the funnel's own predicate decided: names in ddE order and a boolean matrix. */
export const resolvedQuery = (id: string) =>
  queryOptions({
    queryKey: ["resolved", id],
    queryFn: () => unwrap(api.GET("/api/runs/{run_id}/resolved", { params: { path: { run_id: id } } })),
  });

/**
 * What made one candidate's paired ΔΔE: its poses, the steps that ran with the settings and seconds each one took,
 * and the engine, build, config and calc log behind them. The key is the one `LineageInspector` has always used, so
 * the inspector and the trace share one cache entry per candidate.
 *
 * The route also serves the run's own half of that join when no candidate is named (`runLineageQuery`), so its body
 * is a union of the two shapes. A call that names a candidate is always answered with the candidate's shape, and
 * this narrows to it rather than making every reader of a mean or a pose handle a body it cannot be served.
 */
export const lineageQuery = (id: string, candidate: string | undefined) =>
  queryOptions({
    queryKey: ["lineage", id, candidate],
    queryFn: async () => {
      const got = await unwrap(
        api.GET("/api/runs/{run_id}/lineage", {
          params: { path: { run_id: id }, query: { candidate: candidate ?? "" } },
        }),
      );
      if (!("mean" in got)) throw new Error(`the lineage of ${candidate ?? "(no candidate)"} came back without one`);
      return got;
    },
  });

/**
 * The run's own half of a lineage: the steps it ran and the seconds each took, with no candidate named.
 *
 * The stage log is the run's, not a candidate's, which is why this answers without one. `GET /api/runs/{id}/stages`
 * now carries each stage's seconds too, and carries them for the gates and the cut as well, which the stage log
 * holds no entry for; this route stays the one that answers for a record written before those seconds were
 * recorded in the funnel.
 */
export const runLineageQuery = (id: string) =>
  queryOptions({
    queryKey: ["lineage", id, null],
    queryFn: async () => {
      const got = await unwrap(api.GET("/api/runs/{run_id}/lineage", { params: { path: { run_id: id } } }));
      if ("mean" in got) throw new Error("the lineage route named a candidate that was not asked for");
      return got;
    },
  });

/** The stages a run executed, with the settings each one ran under: the knobs beside the numbers. */
export const stagesQuery = (id: string) =>
  queryOptions({
    queryKey: ["stages", id],
    queryFn: () => unwrap(api.GET("/api/runs/{run_id}/stages", { params: { path: { run_id: id } } })),
  });

/** Where candidates were lost per stage, with the generator's rejections when the run had a generation step. */
export const attritionQuery = (id: string) =>
  queryOptions({
    queryKey: ["attrition", id],
    queryFn: () => unwrap(api.GET("/api/runs/{run_id}/attrition", { params: { path: { run_id: id } } })),
  });

export const droppedPosesQuery = (id: string) =>
  queryOptions({
    queryKey: ["dropped_poses", id],
    queryFn: () => unwrap(api.GET("/api/runs/{run_id}/dropped_poses", { params: { path: { run_id: id } } })),
  });

/** The proposals filed against a run, by its input digest (what the proposal store keys them on). */
export const proposalsQuery = (digest: string | undefined) =>
  queryOptions({
    queryKey: ["proposals", digest],
    queryFn: () => unwrap(api.GET("/api/proposals", { params: { query: { run: digest ?? "" } } })),
  });

export const commentsQuery = (id: string | undefined) =>
  queryOptions({
    queryKey: ["comments", id],
    queryFn: () => unwrap(api.GET("/api/runs/{run_id}/comments", { params: { path: { run_id: id ?? "" } } })),
  });

export const tasksQuery = () => queryOptions({ queryKey: ["tasks"], queryFn: () => unwrap(api.GET("/api/tasks")) });

/**
 * What a live run has finished so far, line by line, from its own checkpoint.
 *
 * `GET /api/tasks` gives `done`, `total` and `reused`, three numbers over the whole run, and which candidate is
 * being measured cannot be worked out from them: a run whose first candidate has six poses and whose second has
 * two is not half done when half its SCFs are. These are the lines, so a panel reads that off the run instead.
 *
 * `present` is false with a reason when there is nothing to read: the task is not a run, it has written no line
 * yet, or it finished and deleted the checkpoint, its lines now being in its record.
 */
export const taskCalcsQuery = (id: string, lines = 50) =>
  queryOptions({
    queryKey: ["task-calcs", id, lines],
    queryFn: () =>
      unwrap(api.GET("/api/tasks/{task_id}/calcs", { params: { path: { task_id: id }, query: { lines } } })),
  });

export const whoamiQuery = () => queryOptions({ queryKey: ["whoami"], queryFn: () => unwrap(api.GET("/api/whoami")) });

/**
 * A run's input digest, read out of the run listing: the join proposals need, since they are filed by digest and
 * a page knows only the run's id. `digest` is undefined while the listing loads, when it failed (`runs` says which),
 * or when the run has no digest.
 */
export function useRunDigest(runId: string | undefined) {
  const runs = useQuery({ ...runsQuery(), enabled: runId !== undefined });
  return { digest: runByRef(runs.data, runId)?.digest ?? undefined, runs };
}

/**
 * The pipeline editor's two reads. The ladder changes only when the draft does; the palette's verdicts change
 * every time the chosen place does, so they are separate keys and clicking from place to place refetches only the
 * palette.
 */
export const ladderQuery = (toml: string, baseline: string | null, from: "last run" | "kept config") =>
  queryOptions({
    queryKey: ["ladder", toml, baseline, from],
    queryFn: () =>
      unwrap(
        api.POST("/api/pipelines/ladder", { body: { toml, baseline_toml: baseline, baseline_from: from } }),
      ),
    retry: false,
  });

/** `at` is the chosen insertion point's id; null means none is chosen, and every verdict comes back null. */
export const paletteQuery = (toml: string, at: string | null) =>
  queryOptions({
    queryKey: ["palette", toml, at],
    queryFn: () => unwrap(api.POST("/api/pipelines/palette", { body: { toml, at } })),
    retry: false,
  });

/** The config file a run was executed from, as text: the editor's baseline for what reuse it projects. */
export const runConfigQuery = (runId: string | null) =>
  queryOptions({
    queryKey: ["run-config", runId],
    queryFn: () => unwrap(api.GET("/api/runs/{run_id}/config", { params: { path: { run_id: runId ?? "" } } })),
    retry: false,
  });
