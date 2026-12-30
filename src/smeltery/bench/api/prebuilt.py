"""`GET /api/prebuilt`: the prebuilt pipelines shipped in the wheel, in the landing page's order.

Reading the packaged folders (their configs, inputs, example runs and gallery places) is the prebuilt source's job
(the `PrebuiltSource` port, `adapters/prebuilt_source.py` locally); this module only turns that into the route's
answer.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel

from smeltery.bench.ports.prebuilt_source import Tier
from smeltery.bench.verdict import verdict_of

from . import models as M
from .common import ports

router = APIRouter(prefix="/api", tags=["prebuilt"])


class Prebuilt(BaseModel):
    name: str
    about: str  # what it shows
    needs: str  # what re-running it needs
    teaches: str  # the outcome of the example run and what reading it demonstrates
    tier: Tier  # where the landing page files it: one card per non-variant tier
    variant_of: str | None = None  # the prebuilt this is a variant of, folded under its card
    #: Of the example run; null for an example that ships none, and for one that answers a question about a
    #: method. That kind ranks no candidates, so it has no verdict to be INCOMPLETE about: every result key a
    #: verdict looks for is absent by design, and reporting that as INCOMPLETE would describe a finished run as
    #: a broken ranking rather than a different kind of example. It carries `answer` instead.
    verdict: M.Verdict | None = None
    #: The sentence a method example's shipped run answered, so the landing page can show the answer before
    #: anyone spends the minutes to reproduce it. Null for an example that ranks candidates: its outcome is its
    #: verdict. `results.workflow` is what tells the two apart, here as in the run store and the Runs table.
    answer: str | None = None


def _results(record: dict[str, Any] | None) -> dict[str, Any]:
    results = record.get("results") if isinstance(record, dict) else None
    return results if isinstance(results, dict) else {}


def _is_method_run(record: dict[str, Any] | None) -> bool:
    """Whether the record answers a question about a method, by the key the run store files it under."""
    return isinstance(_results(record).get("workflow"), str)


def _example_answer(record: dict[str, Any] | None) -> str | None:
    answer = _results(record).get("answer") if _is_method_run(record) else None
    return answer if isinstance(answer, str) and answer else None


def _example_verdict(record: dict[str, Any] | None) -> M.Verdict | None:
    if record is None or _is_method_run(record):
        return None
    v = verdict_of(record)
    if v is None:
        return M.Verdict(state="INCOMPLETE", winner=None, floor=None, missing=["run record"])
    return M.Verdict(state=v.state, winner=v.winner, floor=v.floor, missing=list(v.missing))


@router.get("/prebuilt", response_model=list[Prebuilt])
def list_prebuilt(request: Request) -> list[Prebuilt]:
    source = ports(request).prebuilt_source
    out = []
    for n in source.ordered_names():
        lines = source.about(n)
        place = source.place(n)
        record = source.example_record(n)
        out.append(
            Prebuilt(
                name=n,
                about=lines[0] if lines else "",
                needs=lines[1] if len(lines) > 1 else "",
                teaches=lines[2] if len(lines) > 2 else "",
                tier=place.tier,
                variant_of=place.variant_of,
                verdict=_example_verdict(record),
                answer=_example_answer(record),
            )
        )
    return out
