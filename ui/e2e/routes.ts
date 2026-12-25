import { IDX, PIPELINE } from "./bench";

/** Every page of the app, by fixture. A page's feature adds it here so the accessibility checks cover it.
 * Evaluated when tests are collected, so it uses IDX, not .fixture.json (which the server writes later). */
export function routes(): string[] {
  return [
    "/bench",
    // where `/run/:id` lands, for every fixture: the unranked and incomplete ones are the cases whose wording
    // this page is most responsible for.
    ...Object.values(IDX).map((i) => `/run/${i}/summary`),
    `/run/${IDX.a_resolved}/provenance`,
    `/run/${IDX.c_incomplete}/provenance`,
    ...Object.values(IDX).map((i) => `/run/${i}/results`),
    // the trace screen, for every fixture: the unranked, incomplete and no-funnel cases are the ones whose
    // wording about what the record does not carry this page is responsible for
    ...Object.values(IDX).map((i) => `/run/${i}/trace`),
    `/run/${IDX.a_resolved}/poses`,
    `/run/${IDX.e_noposes}/poses`,
    `/structure`,
    `/run/${IDX.a_resolved}/pipeline`,
    `/run/${IDX.a_resolved}/decisions`,
    `/run/${IDX.a_resolved}/proposals`,
    "/studies/bench.study_dag_fixture",
    "/compare",
    "/methods",
    `/pipelines/${PIPELINE}`,
    `/pipelines/${PIPELINE}/editor`,
    `/report/${IDX.a_resolved}`,
    `/report/${IDX.c_incomplete}`,
    "/no/such/page",
  ];
}
