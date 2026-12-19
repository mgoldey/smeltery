# Bench architecture

Bench is a FastAPI backend in `src/smeltery/bench/` with a React and TypeScript frontend in
`ui/`. The backend is ports and adapters: routes call use cases, use cases and routes depend on
port protocols, and `app.py` is the one place that picks concrete adapters. The frontend talks
to the backend only through a client generated from the backend's OpenAPI schema
(`npm run gen:api`), so a changed route is a type error in the UI rather than a runtime surprise.

```mermaid
flowchart LR
  subgraph UI["ui/ (React + TypeScript)"]
    pages["pages/"] --> client["openapi-fetch client<br/>api/schema.d.ts, generated"]
  end
  subgraph Backend["src/smeltery/bench/ (FastAPI)"]
    api["api/<br/>runs, pipelines, work, ..."] --> usecases["use_cases/<br/>launch_run, record_decision, ..."]
    api --> ports["ports/<br/>Protocols"]
    usecases --> ports
    adapters["adapters/"] -. implements .-> ports
    app["app.py<br/>composition root"] -. injects .-> adapters
  end
  client -- "HTTP / JSON" --> api
  adapters --> fs[("run and pipeline files<br/>under ROOT")]
  adapters --> sql[("sqlite<br/>comments, projects, tasks")]
  adapters --> sup["task_supervisor.py<br/>one process per task"]
  sup --> proc["smeltery run"]
  sup -- "exit code, heartbeat, peak RSS" --> sql
```

- **`api/`** holds the routers (`runs`, `pipelines`, `work`, `lineage`, `methods`, `prebuilt`,
  `ligands`, `active_site`, `notebook`). They read the injected ports from `app.state`.
- **`use_cases/`** holds one module per operation, such as `launch_run`, `record_decision`,
  `compare_arms`, `publish_report` and `seed_demo`.
- **`ports/`** holds the protocols: `RunStore`, `PipelineStore`, `TaskQueue`, `CommentStore`,
  `ProjectStore`, `ArtifactStore`, `StructureSource`, `MethodDefaults`, `Identity` and `Clock`.
- **`adapters/`** implements them. Runs, pipelines and artefacts are files under ROOT; comments,
  projects and the task table are sqlite (`comments.sqlite`, `projects.sqlite`, `tasks.sqlite`).
  `SubprocessTaskQueue` hands each launch to a `task_supervisor.py` process, which owns the
  `smeltery run` child, reaps its exit code and writes status, heartbeat and peak RSS to sqlite
  itself. That is what makes a job's fate survive restarting the API: the server only reads the
  table and signals, so a queued run still starts, and a finished one is still recorded as
  finished, if Bench is restarted mid-flight. `TemporalTaskQueue` is the alternative backed by
  Temporal.

Tests can build the app with fakes for any port (`tests/bench/fakes.py`).
