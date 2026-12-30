"""Port: threads anchored to a run, candidate or pose."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import List, Protocol


@dataclass
class Comment:
    id: str
    anchor_type: str  # run | candidate | pose
    anchor_id: str
    author: str
    body: str
    created_at: datetime
    parent_id: str | None = None
    run: str | None = None
    anchor_text: str = ""

    @property
    def anchor(self) -> str:
        if self.anchor_text:
            return self.anchor_text
        if self.anchor_type and self.anchor_id:
            return f"{self.anchor_type}:{self.anchor_id}"
        return self.anchor_id or self.anchor_type or ""


class CommentStore(Protocol):
    def add(
        self,
        *,
        run: str,
        author: str,
        body: str,
        anchor: str | None = None,
        parent_id: str | None = None,
    ) -> Comment:
        """Add a comment to `run`. `anchor` is free text (e.g. `candidate:4-F`); it defaults to `run:<run>`."""
        ...

    def for_run(self, run: str) -> List[Comment]:
        """The comments on `run`, oldest first, in a total order; empty for an unknown run.

        Two comments written in the same second tie on `created_at`, so the order among them is still defined
        rather than left to the store: the read mark asks which came before which.
        """
        ...

    def list(
        self,
        anchor_type: str | None = None,
        anchor_id: str | None = None,
    ) -> List[Comment]: ...

    def get(self, comment_id: str) -> Comment | None: ...

    def mark_read(self, run: str, reader: str, read_through: str) -> None:
        """Record that `reader` has read `run`'s comments through comment `read_through`, stored as given.

        An id rather than a time: `created_at` has one-second resolution, so two comments written in the same
        second share one and a time would read both when the reader had seen one. Whether a mark is forward of the
        stored one is a question about `for_run`'s order, which the caller holds, so the caller decides.
        """
        ...

    def read_through(self, run: str, reader: str) -> str | None:
        """The id of the comment this reader has read `run` through, or None where they have read none of it. None
        is not the same as a run with no comments: nobody has read it, which is why "unread" can be said at all."""
        ...
