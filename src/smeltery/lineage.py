"""Where a run came from: `results.lineage`, the pipeline it was launched from and the run that pipeline was built
from.

A run record names no pipeline folder, by design: a folder can be renamed, and a record that named one would be
wrong the moment it was. So a pipeline carries a stable id (`bench.ports.pipeline_store.LINEAGE`) and the record
names that instead. The parent run is named the same way, by content: its input digest, and the `record_sha256`
stamp that says which version of its answer was forked.

Both halves arrive on the command line (`--from-pipeline`, `--from-run`), because the run has no other way to know:
it reads a staged copy of the config in its own OUT directory, and nothing in that copy says which pipeline the
copy was made from. Bench passes them when it launches a pipeline; a run started by hand has no lineage and records
none, which is honest rather than empty.

Nothing here carries a time. `forked_at` would be a wall clock in `results`, and `reuse.visible_digest` hashes
`results` to decide what an analysis saw, so a time in there would give two identical runs two different keys. The
core record's `ext` namespace is where a time belongs.
"""

from __future__ import annotations

#: The key in `results` that this module owns.
KEY = "lineage"


def _split(value: str | None, name: str, hash_key: str) -> dict | None:
    """`"id"` or `"id:sha256"` as `{name: id}` or `{name: id, hash_key: sha256}`; None for nothing.

    The hash is optional because the id alone already answers "which one", and a caller that cannot read the hash
    should still be able to say that much. A value with no id before the colon is nothing, not an empty id.
    """
    if not value:
        return None
    ident, _, sha = value.partition(":")
    if not ident:
        return None
    out = {name: ident}
    if sha:
        out[hash_key] = sha
    return out


def block(from_pipeline: str | None, from_run: str | None) -> dict | None:
    """`results.lineage`, or None when neither half is known.

    None rather than `{}`: a run launched by hand came from no pipeline, and a reader must be able to tell that
    from a run whose pipeline could not be named. An empty object would read as the second.
    """
    template = _split(from_pipeline, "id", "config_sha256")
    parent = _split(from_run, "input_digest", "record_sha256")
    if template is None and parent is None:
        return None
    out: dict = {}
    if template is not None:
        out["template"] = template
    if parent is not None:
        out["parent_run"] = parent
    return out
