import { Suspense, lazy } from "react";
import { NeedsWrite } from "./components/ReadOnly";
import { Navigate, Route, Routes, useLocation } from "react-router-dom";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { BenchHome } from "./pages/BenchHome";
import { NotFound } from "./pages/NotFound";
import { RunLayout } from "./pages/run/RunLayout";

// Each page loads its own chunk when its route opens, so the first page pays for the shell and the page it shows.
const Compare = lazy(() =>
  import("./pages/Compare").then((m) => ({ default: m.Compare })),
);
const Methods = lazy(() =>
  import("./pages/Methods").then((m) => ({ default: m.Methods })),
);
const WorkflowRun = lazy(() =>
  import("./pages/WorkflowRun").then((m) => ({ default: m.WorkflowRun })),
);
const PipelineEditor = lazy(() =>
  import("./pages/PipelineEditor").then((m) => ({ default: m.PipelineEditor })),
);
const Notebook = lazy(() =>
  import("./pages/Notebook").then((m) => ({ default: m.Notebook })),
);
const Report = lazy(() =>
  import("./pages/Report").then((m) => ({ default: m.Report })),
);
const Decisions = lazy(() =>
  import("./pages/run/Decisions").then((m) => ({ default: m.Decisions })),
);
const Proposals = lazy(() =>
  import("./pages/run/Proposals").then((m) => ({ default: m.Proposals })),
);
const Study = lazy(() =>
  import("./pages/Study").then((m) => ({ default: m.Study })),
);
const Overview = lazy(() =>
  import("./pages/run/Overview").then((m) => ({ default: m.Overview })),
);
const Poses = lazy(() =>
  import("./pages/run/Poses").then((m) => ({ default: m.Poses })),
);
const Results = lazy(() =>
  import("./pages/run/Results").then((m) => ({ default: m.Results })),
);
const Summary = lazy(() =>
  import("./pages/run/Summary").then((m) => ({ default: m.Summary })),
);
const Trace = lazy(() =>
  import("./pages/run/Trace").then((m) => ({ default: m.Trace })),
);
const Structure = lazy(() =>
  import("./pages/run/Structure").then((m) => ({ default: m.Structure })),
);
const Workspace = lazy(() =>
  import("./pages/run/Workspace").then((m) => ({ default: m.Workspace })),
);
const RunPipeline = lazy(() =>
  import("./pages/run/Workspace").then((m) => ({ default: m.RunPipeline })),
);

export function App() {
  const { pathname } = useLocation();
  return (
    <ErrorBoundary resetKey={pathname}>
      <Suspense fallback={<p className="lede">Loading the page.</p>}>
        <Routes>
          <Route path="/" element={<Navigate to="/bench" replace />} />
          <Route path="/bench" element={<BenchHome />} />
          <Route path="/studies/:module" element={<Study />} />
          <Route path="/report/:runId" element={<Report />} />
          <Route path="/campaigns/:id" element={<Notebook />} />
          <Route path="/compare" element={<Compare />} />
          <Route path="/methods" element={<Methods />} />
          <Route path="/workflow-run/:runId" element={<WorkflowRun />} />
          <Route
            path="/pipelines/:name"
            element={
              <NeedsWrite what="Pipeline editor">
                <Workspace />
              </NeedsWrite>
            }
          />
          {/* The editor screen: the palette, the ladder of named places and the inspector. The step workspace at
              /pipelines/:name stays as it is; this is the same draft seen as blocks filling the fixed funnel. */}
          <Route
            path="/pipelines/:name/editor"
            element={
              <NeedsWrite what="Pipeline editor">
                <PipelineEditor />
              </NeedsWrite>
            }
          />
          {/* The structure inspector never referenced a run, so it lives at the top level rather than pretending
              to be a view of one. */}
          <Route
            path="/structure"
            element={
              <NeedsWrite what="Structure">
                <Structure />
              </NeedsWrite>
            }
          />
          <Route path="/run/:runId" element={<RunLayout />}>
            {/* A run opens on what it is and what it answered, not on the ΔΔE table: Results answers a question
                the reader has not been told yet. Every link that names a tab still lands on that tab. */}
            <Route index element={<Navigate to="summary" replace />} />
            <Route path="summary" element={<Summary />} />
            <Route path="results" element={<Results />} />
            {/* The walk from a result to the computation behind it: the clickable ladder and the provenance panel.
                Summary stays the plain read it is; nothing on it is a control. */}
            <Route path="trace" element={<Trace />} />
            <Route path="poses" element={<Poses />} />
            <Route
              path="decisions"
              element={
                <NeedsWrite what="Decisions">
                  <Decisions />
                </NeedsWrite>
              }
            />
            <Route path="proposals" element={<Proposals />} />
            <Route path="provenance" element={<Overview />} />
            {/* Links written before the rename, and the old redirect-tab, still resolve. */}
            <Route path="overview" element={<Navigate to="../provenance" replace />} />
            <Route path="structure" element={<Navigate to="/structure" replace />} />
            <Route path="pipeline" element={<RunPipeline />} />
          </Route>
          <Route path="*" element={<NotFound />} />
        </Routes>
      </Suspense>
    </ErrorBoundary>
  );
}
