"""Port: find and read runs. Each row carries the run's stable `id` (see `adapters/run_store.run_id`)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class RunStore(Protocol):
    def list_runs(self, root: str | Path | None = None) -> list[dict[str, Any]]: ...

    def list_workflow_runs(self, root: str | Path | None = None) -> list[dict[str, Any]]:
        """The runs `list_runs` leaves out: a benchmark, a ladder or a reaction path (`smeltery.workflows`).

        They are a separate list because they are a different shape, not a lesser one. A screen run ranks
        candidates and has a verdict; these answer a question about a method and have none, so the columns that
        describe one describe nothing about the other. Left in one list they would read as runs with every
        interesting field missing.
        """
        ...

    def read_run(self, path: str | Path) -> Any:
        """Return a `smeltery.run_view.Run`."""
        ...

    def find_runs(self, root: str | Path | None = None) -> list[Path]: ...

    def read_record(self, path: str | Path) -> dict[str, Any] | None:
        """The record's raw JSON object, or None when it is unreadable or not an object."""
        ...
