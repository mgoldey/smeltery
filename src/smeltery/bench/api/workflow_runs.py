"""Runs that answer a question about a method rather than ranking candidates: a benchmark, a ladder, a path.

`smeltery.workflows` writes these, and until now Bench left them out of its listing with a comment saying why:
they rank no candidates and have no verdict, so every column of the Runs table is empty for them. Leaving them
out was right. Leaving them nowhere was not. A benchmark that computes for three minutes and then cannot be read
in the app is the same gap as a screen run that does not say what it answered.

What a workflow knows about its own results stays with the workflow. Each module writes `results["answer"]`, one
sentence, and a `format_results` that lays out its own table -- entries against a reference, a ladder of levels,
a barrier with and without a catalyst -- and those shapes have nothing in common beyond being tables. So this
serves the sentence, the workflow's own rendering of the table, and the structured section beside it, rather than
teaching Bench three layouts it would then have to keep in step with the three workflows.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .common import ports

router = APIRouter(prefix="/api", tags=["workflow-runs"])


class WorkflowRunRow(BaseModel):
    """One workflow run in the listing."""

    id: str
    path: str
    workflow: str = Field(description="which workflow wrote it: benchmark, refine or reaction")
    campaign: str | None = None
    digest: str | None = None
    answer: str | None = Field(default=None, description="the run's own one-sentence answer, as it recorded it")
    seconds: float | None = None


class WorkflowRunDoc(BaseModel):
    """One workflow run, read.

    `table` is the workflow's own `format_results`, the same text `smeltery run` prints, so the app and the
    terminal cannot disagree about what a run answered. `section` is the structured data behind it, for a later
    screen that wants to draw it rather than show it.
    """

    id: str
    workflow: str
    campaign: str | None = None
    digest: str | None = None
    answer: str | None = None
    table: str | None = Field(default=None, description="the workflow's own table; None when it could not render")
    table_error: str | None = Field(default=None, description="why the table could not be rendered, if it could not")
    section: dict[str, Any] = Field(default_factory=dict, description="the workflow's own results section")
    files: list[str] = Field(default_factory=list, description="geometry and other files the run wrote beside it")
    calculations: dict[str, Any] = Field(default_factory=dict)
    seconds: float | None = None


def _rows(request: Request) -> list[dict]:
    return ports(request).run_store.list_workflow_runs()


def _row(request: Request, run_id: str) -> dict:
    for r in _rows(request):
        if r.get("id") == run_id:
            return r
    raise HTTPException(status_code=404, detail=f"no workflow run {run_id!r}; {len(_rows(request))} known")


@router.get("/workflow-runs", response_model=list[WorkflowRunRow])
def list_workflow_runs(request: Request) -> Any:
    """Every benchmark, ladder and path run under ROOT, with the sentence each one answered."""
    return [WorkflowRunRow(**{k: v for k, v in r.items() if k in WorkflowRunRow.model_fields}) for r in _rows(request)]


@router.get("/workflow-runs/{run_id}", response_model=WorkflowRunDoc)
def read_workflow_run(request: Request, run_id: str) -> Any:
    """One workflow run: its answer, its own table, and the section behind it."""
    r = _row(request, run_id)
    raw = ports(request).run_store.read_record(r["path"])
    if raw is None:
        raise HTTPException(status_code=409, detail=f"{r['path']}: unreadable run record")
    results = raw.get("results") if isinstance(raw.get("results"), dict) else {}
    kind = str(results.get("workflow") or r["workflow"])

    table, table_error = None, None
    try:
        from smeltery import workflows

        table = workflows.module(kind).format_results(results)
    except Exception as e:  # noqa: BLE001
        # A record written by a workflow this build does not have, or one whose section is older than its
        # formatter. The answer and the section are still worth serving: a page that shows them is more use than
        # a 500, and the reason says which it was.
        table_error = f"this build cannot lay out a {kind!r} run's table: {type(e).__name__}: {e}"

    # Bound once and then narrowed: two `get` calls of the same key cannot be narrowed together, so the type
    # stays `Any | None | dict` and the model's `Mapping[str, Any]` rejects it.
    raw_section = results.get(kind)
    section: dict[str, Any] = raw_section if isinstance(raw_section, dict) else {}
    raw_calcs = results.get("calculations")
    calcs: dict[str, Any] = raw_calcs if isinstance(raw_calcs, dict) else {}
    raw_files = results.get("files")
    files = [x for x in raw_files if isinstance(x, str)] if isinstance(raw_files, list) else []
    return WorkflowRunDoc(
        id=r["id"],
        workflow=kind,
        campaign=r.get("campaign"),
        digest=r.get("digest"),
        answer=results.get("answer") if isinstance(results.get("answer"), str) else None,
        table=table,
        table_error=table_error,
        section=section,
        files=files,
        calculations=calcs,
        seconds=r.get("seconds"),
    )
