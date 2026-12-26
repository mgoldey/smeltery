"""Bench: the FastAPI app that serves the API under /api and the built React app (ui/) at every other path.

`create_app` takes every port as a keyword argument, so tests pass fakes and a deployed service passes other adapters;
`build_app` is the one composition root that wires the local adapters and the request guard (`security.py`).
`smeltery bench ROOT` serves `build_app(ROOT)`.
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import shutil
import socket
import sys
import tempfile
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .adapters.task_supervisor import LOG_JSON_ENV, LOG_LEVEL_ENV, setup_logging
from .adapters.workspace_root import ROOT_ENV, default_root
from .api import (
    active_site,
    ligands,
    lineage,
    methods,
    notebook,
    pipelines,
    prebuilt,
    runs,
    spectra,
    work,
    workflow_runs,
)
from .api.common import install_run_ref_deprecation
from .errors import install_errors
from .ports.task_queue import StoppableTasks
from .security import TOKEN_ENV, SecurityConfig, install, is_loopback

#: Where `npm run build` (in ui/) writes the app. Build output: never edited or committed.
WEB_DIR = Path(__file__).resolve().parent / "web"

# Vite names everything under assets/ by content hash, so a URL never changes meaning: cache it for good. index.html
# keeps one name and points at the current hashes, so it must be revalidated or a redeploy would never be seen.
_IMMUTABLE = "public, max-age=31536000, immutable"
_REVALIDATE = {"Cache-Control": "no-cache"}


class _HashedAssets(StaticFiles):
    def file_response(self, *args: Any, **kwargs: Any) -> Any:
        response = super().file_response(*args, **kwargs)
        if response.status_code == 200:
            response.headers["Cache-Control"] = _IMMUTABLE
        return response


BUILD_HINT = "the Bench UI is not built: run `cd ui && npm ci && npm run build`"


@dataclass
class Settings:
    """What the app needs that is not a port: where it serves from, which studies it shows, the study cache."""

    root: Path = field(default_factory=lambda: Path(tempfile.mkdtemp()))
    studies: tuple[str, ...] = ()
    cache_dir: Path | None = None
    web_dir: Path = WEB_DIR

    def __post_init__(self) -> None:
        self.root = Path(self.root)
        if self.cache_dir is None:
            self.cache_dir = self.root / ".smeltery" / "study-cache"


_log = logging.getLogger(__name__)
MIN_FREE_BYTES = 100 * 2**20

HOST_ENV = "SMELTERY_BENCH_HOST"
PORT_ENV = "SMELTERY_BENCH_PORT"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765


def port_in_use(host: str, port: int) -> OSError | None:
    """The error binding (host, port) raises, or None when it is free. A probe: the socket is closed at once."""
    try:
        socket.create_server((host, port), family=socket.AF_INET6 if ":" in host else socket.AF_INET).close()
    except OSError as e:
        return e
    return None


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncGenerator[None]:
    yield
    await run_in_threadpool(_shutdown, app)


def _shutdown(app: FastAPI) -> None:
    """Tell the operator what Bench leaves running, and stop it when asked to. Never raises: a shutdown that fails
    would only hide why Bench was stopping."""
    q = app.state.task_queue
    if not isinstance(q, StoppableTasks):
        _log.info("shutting down; this task backend runs work elsewhere, so there is nothing for Bench to report")
        return
    try:
        live = q.live_tasks()
        if not live:
            _log.info("shutting down; no tasks are running")
            return
        listing = ", ".join(f"{t['id']} (pid {t['pid']})" if t["pid"] else f"{t['id']} ({t['status']})" for t in live)
        if app.state.stop_tasks_on_exit:
            _log.warning("shutting down; stopping %d live task(s): %s", len(live), listing)
            q.stop_live("stopped: Bench was shut down with --stop-tasks-on-exit")
        else:
            _log.warning(
                "shutting down; %d task(s) keep running and will be reported by the next Bench on this root: %s. "
                "Pass --stop-tasks-on-exit to stop them instead.",
                len(live),
                listing,
            )
    except Exception:  # noqa: BLE001
        _log.exception("could not inspect or stop the live tasks while shutting down")


def _ready_checks(root: Path, task_queue: Any) -> dict[str, dict[str, Any]]:
    """Each readiness check as {"ok": bool, "detail": str}. A Temporal-backed queue is not probed: never required."""
    checks: dict[str, dict[str, Any]] = {}
    checks["root_writable"] = {"ok": root.is_dir() and os.access(root, os.W_OK), "detail": str(root)}
    ok, detail = task_queue.ready()
    checks["task_queue"] = {"ok": ok, "detail": detail}
    try:
        free = shutil.disk_usage(root).free
        checks["disk_free"] = {"ok": free >= MIN_FREE_BYTES, "detail": f"{free // 2**20} MiB free"}
    except OSError as e:
        checks["disk_free"] = {"ok": False, "detail": str(e)}
    return checks


class WhoAmI(BaseModel):
    user: str
    root: str
    read_only: bool = False


def create_app(
    *,
    run_store: Any,
    task_queue: Any,
    identity: Any,
    clock: Any,
    project_store: Any = None,
    comment_store: Any = None,
    artifact_store: Any = None,
    structure_source: Any = None,
    pipeline_store: Any = None,
    method_defaults: Any = None,
    prebuilt_source: Any = None,
    run_progress: Any = None,
    settings: Settings | None = None,
    security: SecurityConfig | None = None,
    stop_tasks_on_exit: bool = False,
) -> FastAPI:
    """`security`, when given, puts the Host/Origin/token guard in front of every route; `build_app` always gives it.

    On shutdown (SIGINT or SIGTERM under uvicorn) the app logs the tasks that are still live; with
    `stop_tasks_on_exit` it also stops them. Tasks run in their own sessions, so by default they outlive Bench."""
    settings = settings or Settings()
    local = settings.root / ".smeltery" / "bench"
    if comment_store is None:
        from .adapters.comment_store import SqliteCommentStore

        comment_store = SqliteCommentStore(local / "comments.sqlite", clock=clock)
    if project_store is None:
        from .adapters.project_store import SqliteProjectStore

        project_store = SqliteProjectStore(local / "projects.sqlite")
    if artifact_store is None:
        from .adapters.artifact_store import FilesystemArtifactStore

        artifact_store = FilesystemArtifactStore(local / "artifacts")
    if structure_source is None:
        from .adapters.structure_source import LocalStructureSource

        structure_source = LocalStructureSource(local / "structures")

    if pipeline_store is None:
        from .adapters.pipeline_store import FilesystemPipelineStore

        pipeline_store = FilesystemPipelineStore(settings.root)

    if method_defaults is None:
        from .adapters.method_defaults import FilesystemMethodDefaults

        method_defaults = FilesystemMethodDefaults(local / "methods.toml")

    if prebuilt_source is None:
        from .adapters.prebuilt_source import PackagedPrebuilts

        prebuilt_source = PackagedPrebuilts()

    if run_progress is None:
        # Per app, not per process: the progress cache remembers checkpoint files by path, and two apps (two roots,
        # or every test's app) must not read each other's counts.
        from .adapters.run_progress import RunProgress

        run_progress = RunProgress()

    app = FastAPI(title="smeltery bench", version="1", lifespan=_lifespan)
    st = app.state
    st.run_store, st.task_queue, st.identity, st.clock = run_store, task_queue, identity, clock
    st.project_store, st.comment_store, st.artifact_store = project_store, comment_store, artifact_store
    st.structure_source, st.settings = structure_source, settings
    st.pipeline_store = pipeline_store
    st.method_defaults = method_defaults
    st.prebuilt_source, st.run_progress = prebuilt_source, run_progress
    st.stop_tasks_on_exit = stop_tasks_on_exit
    st.structures = {}  # sha256 -> PDB text of structures opened this session (a cache, rebuilt by reopening)
    install_errors(app)
    install_run_ref_deprecation(app)
    if security is not None:
        install(app, security)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/livez", include_in_schema=False)
    def livez() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz", include_in_schema=False)
    def readyz() -> JSONResponse:
        checks = _ready_checks(settings.root, task_queue)
        ok = all(c["ok"] for c in checks.values())
        return JSONResponse({"status": "ok" if ok else "unavailable", "checks": checks}, status_code=200 if ok else 503)

    @app.get("/api/whoami", response_model=WhoAmI)
    def whoami(request: Request) -> WhoAmI:
        """Who is using Bench, and what the server allows: the UI reads `read_only` to hide what would be refused."""
        return WhoAmI(
            user=request.app.state.identity.current(),
            root=str(request.app.state.settings.root),
            read_only=security is not None and security.read_only,
        )

    app.include_router(runs.router)
    app.include_router(workflow_runs.router)
    app.include_router(spectra.router)
    app.include_router(lineage.router)
    app.include_router(work.router)
    app.include_router(active_site.router)
    app.include_router(ligands.router)
    app.include_router(pipelines.router)
    app.include_router(prebuilt.router)
    app.include_router(methods.router)
    app.include_router(notebook.router)

    index = settings.web_dir / "index.html"
    if index.is_file():
        assets = settings.web_dir / "assets"
        if assets.is_dir():
            app.mount("/assets", _HashedAssets(directory=str(assets)), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str) -> FileResponse:
            if path.startswith("api/") or path == "api":
                raise HTTPException(status_code=404, detail=f"no API route /{path}")
            f = settings.web_dir / path
            if path and f.is_file() and settings.web_dir in f.resolve().parents:
                return FileResponse(f, headers=_REVALIDATE)
            return FileResponse(index, headers=_REVALIDATE)

    return app


def build_app(
    root: str | Path,
    *,
    studies: tuple[str, ...] = (),
    web_dir: Path = WEB_DIR,
    host: str = "127.0.0.1",
    allowed_hosts: tuple[str, ...] = (),
    token: str | None = None,
    max_runs: int = 1,
    stop_tasks_on_exit: bool = False,
    read_only: bool = False,
    task_queue: Any = None,
) -> FastAPI:
    """The composition root: local adapters, everything under ROOT/.smeltery/bench/, behind the request guard.

    `host` is the address the server binds; it and `allowed_hosts` join the loopback names a request's Host may
    carry. `token`, when set, is required on every request (see `security.py`). `max_runs` is how many launched
    runs execute at once; the rest wait as queued. `read_only` refuses every POST/PUT/PATCH/DELETE with 403.
    `task_queue` replaces the local subprocess queue (`smeltery serve` passes the Temporal one); `max_runs` then
    does not apply."""
    from .adapters.identity import LocalIdentity
    from .adapters.run_store import FilesystemRunStore
    from .adapters.task_queue import SubprocessTaskQueue
    from .ports.clock import SystemClock

    root = Path(root).resolve()
    local = root / ".smeltery" / "bench"
    return create_app(
        run_store=FilesystemRunStore(root),
        task_queue=task_queue
        if task_queue is not None
        else SubprocessTaskQueue(local / "tasks", max_concurrent_runs=max_runs),
        identity=LocalIdentity(),
        clock=SystemClock(),
        settings=Settings(root=root, studies=tuple(studies), web_dir=web_dir),
        security=SecurityConfig(
            bind_host=host, allowed_hosts=tuple(allowed_hosts), token=token or None, read_only=read_only
        ),
        stop_tasks_on_exit=stop_tasks_on_exit,
    )


STOP_TASKS_ENV = "SMELTERY_BENCH_STOP_TASKS_ON_EXIT"
READ_ONLY_ENV = "SMELTERY_BENCH_READ_ONLY"
_TRUE = ("1", "true", "yes")
LOG_LEVELS = ("debug", "info", "warning", "error")
_TOKEN_QUERY = re.compile(r"([?&]token=)[^&\s\"]*")


def _redact_token(record: logging.LogRecord) -> bool:
    """A logging filter: blank the value of a `token=` query parameter in an access-log line. Never drops one."""
    if isinstance(record.args, tuple):
        record.args = tuple(_TOKEN_QUERY.sub(r"\1***", a) if isinstance(a, str) else a for a in record.args)
    record.msg = _TOKEN_QUERY.sub(r"\1***", record.msg) if isinstance(record.msg, str) else record.msg
    return True


def main(argv: list[str] | None = None, *, task_queue: Any = None) -> int:
    ap = argparse.ArgumentParser(prog="smeltery bench", description="Serve Bench for the runs under ROOT.")
    ap.add_argument(
        "root",
        nargs="?",
        default=None,
        help=f"workspace directory (default: ${ROOT_ENV}, else ~/.local/share/smeltery/bench); created if missing",
    )
    ap.add_argument(
        "--demo", action="store_true", help="seed ROOT with every prebuilt pipeline and open a finished run"
    )
    ap.add_argument("--host", default=None, help=f"address to bind (default: ${HOST_ENV}, else {DEFAULT_HOST})")
    ap.add_argument(
        "--allow-host",
        action="append",
        default=[],
        metavar="NAME",
        help="another Host name browsers may use to reach Bench, e.g. this machine's DNS name (repeatable)",
    )
    ap.add_argument("--token", default=None, help=f"require this token on every request (default: ${TOKEN_ENV})")
    ap.add_argument("--port", type=int, default=None, help=f"port (default: ${PORT_ENV}, else {DEFAULT_PORT})")
    ap.add_argument("--study", action="append", default=[], help="a study's Python module path (repeatable)")
    ap.add_argument("--open", action="store_true", help="open a browser")
    ap.add_argument(
        "--max-runs", type=int, default=1, help="launched runs at once; the rest wait as queued (default 1)"
    )
    ap.add_argument(
        "--log-level",
        choices=LOG_LEVELS,
        default=None,
        help=f"logging threshold (default info; ${LOG_LEVEL_ENV}). info logs every task lifecycle transition; "
        "debug adds one line per HTTP request",
    )
    ap.add_argument(
        "--log-json",
        action="store_true",
        default=None,
        help=f"log one JSON object per line instead of text (${LOG_JSON_ENV}=1)",
    )
    ap.add_argument(
        "--stop-tasks-on-exit",
        action="store_true",
        default=None,
        help=f"on shutdown, cancel queued tasks and terminate running ones (default: leave them running; "
        f"${STOP_TASKS_ENV}=1). What Docker should use.",
    )
    ap.add_argument(
        "--read-only",
        action="store_true",
        default=None,
        help=f"refuse every write (POST/PUT/PATCH/DELETE) with 403 and hide the controls that would write, so Bench "
        f"can be shown publicly (${READ_ONLY_ENV}=1)",
    )
    args = ap.parse_args(argv)
    args.host = args.host or os.environ.get(HOST_ENV) or DEFAULT_HOST
    if args.port is None:
        env_port = os.environ.get(PORT_ENV)
        try:
            args.port = int(env_port) if env_port else DEFAULT_PORT
        except ValueError:
            print(f"smeltery bench: {PORT_ENV}={env_port!r} is not a port number", file=sys.stderr)
            return 2
    root = Path(args.root).expanduser() if args.root else default_root()
    token = args.token or os.environ.get(TOKEN_ENV) or None
    if not is_loopback(args.host) and token is None:
        print(
            f"smeltery bench: --host {args.host} is reachable from other machines, and Bench can start work; "
            f"refusing to serve it without a token. Pass --token SECRET or set {TOKEN_ENV}.",
            file=sys.stderr,
        )
        return 2
    if not (WEB_DIR / "index.html").is_file():
        print(BUILD_HINT, file=sys.stderr)
        return 2
    busy = port_in_use(args.host, args.port)
    if busy is not None:
        print(
            f"smeltery bench: port {args.port} on {args.host} is not available ({busy.strerror or busy}). "
            f"Another Bench may already be running there; pass --port N or set {PORT_ENV}.",
            file=sys.stderr,
        )
        return 1
    import uvicorn

    if args.max_runs < 1:
        ap.error("--max-runs must be at least 1")
    root.mkdir(parents=True, exist_ok=True)
    landing = ""
    if args.demo:
        from .adapters.pipeline_store import FilesystemPipelineStore
        from .adapters.prebuilt_source import PackagedPrebuilts
        from .adapters.run_store import FilesystemRunStore
        from .use_cases.seed_demo import landing_path, seed_demo

        added = seed_demo(FilesystemPipelineStore(root), PackagedPrebuilts())
        landing = landing_path(FilesystemRunStore(root))
        what = "added " + ", ".join(added) if added else "already seeded"
        print(
            f"smeltery bench: demo workspace {root.resolve()} ({what})",
            file=sys.stderr,
            flush=True,
        )
    level = args.log_level or os.environ.get(LOG_LEVEL_ENV, "info").lower()
    if level not in LOG_LEVELS:
        ap.error(f"${LOG_LEVEL_ENV} must be one of {', '.join(LOG_LEVELS)}, got {level!r}")
    as_json = bool(args.log_json) or os.environ.get(LOG_JSON_ENV, "").lower() in _TRUE
    setup_logging(level, as_json)
    os.environ[LOG_LEVEL_ENV], os.environ[LOG_JSON_ENV] = level, "1" if as_json else "0"  # task supervisors inherit
    app = build_app(
        root,
        studies=tuple(args.study),
        host=args.host,
        allowed_hosts=tuple(args.allow_host),
        token=token,
        max_runs=args.max_runs,
        stop_tasks_on_exit=bool(args.stop_tasks_on_exit) or os.environ.get(STOP_TASKS_ENV, "").lower() in _TRUE,
        read_only=bool(args.read_only) or os.environ.get(READ_ONLY_ENV, "").lower() in _TRUE,
        task_queue=task_queue,
    )
    # uvicorn runs at log_level="warning", so without this line a healthy server prints nothing and looks hung.
    shown = args.host if args.host not in ("0.0.0.0", "::") else "localhost"
    shown = f"[{shown}]" if ":" in shown else shown  # an IPv6 literal in a URL
    url = f"http://{shown}:{args.port}/"
    print(f"smeltery bench: serving {root.resolve()} at {url} (Ctrl+C stops)", file=sys.stderr, flush=True)
    if landing and token is None:  # with a token the sign-in redirect lands on `/`, where the runs are listed
        url = url.rstrip("/") + landing
        print(f"smeltery bench: the demo's finished run is at {url}", file=sys.stderr, flush=True)
    if token is not None:
        url = f"{url}?token={quote(token, safe='')}"  # visiting it once sets the cookie the UI then carries
        print(f"smeltery bench: open {url} to sign this browser in", file=sys.stderr, flush=True)
    if args.open:
        import threading
        import webbrowser

        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    # log_config=None: uvicorn's loggers propagate to the root handler set up above, so the format is ours.
    # The access log is debug-only and redacted: a request line carries the query string, and the first visit's is
    # `?token=SECRET`.
    logging.getLogger("uvicorn.access").addFilter(_redact_token)
    uvicorn.run(app, host=args.host, port=args.port, log_level=level, log_config=None, access_log=level == "debug")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
