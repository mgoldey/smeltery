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

`forked_at` is the one wall clock in the block, and it is here rather than only in the core record's `ext` because
the reason for keeping it out no longer holds. A time in `results` would ordinarily give two otherwise identical
runs two different analysis keys, since `reuse.visible_digest` hashes `results` to decide what an analysis could
read. But `lineage` is excluded from that hash outright, so that forking a run does not invalidate its parent's
analyses, and the exclusion covers the time with everything else. `tests/test_lineage.py` pins it. The core record
then gets the whole block, time included, from the legacy record it is built from, with no second path for it.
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


def block(
    from_pipeline: str | None,
    from_run: str | None,
    forked_at: str | None = None,
    rebuilt_from_record: str | None = None,
) -> dict | None:
    """`results.lineage`, or None when neither half is known.

    None rather than `{}`: a run launched by hand came from no pipeline, and a reader must be able to tell that
    from a run whose pipeline could not be named. An empty object would read as the second.

    `forked_at` is when the pipeline was built from the parent run, as the workspace recorded it at that moment. It
    goes on `parent_run`, since that is what it is a time for, and is dropped where there is no parent: a time with
    nothing to be the time of says less than nothing.

    `rebuilt_from_record` says that the pipeline this run came from was not a copy of the parent's config but a
    reconstruction from the parent's record, and what that reconstruction could not recover. It goes on
    `parent_run` for the same reason `forked_at` does, and it has to be recorded rather than inferred: the
    rebuilt config is a real file with real settings, so nothing in the text itself says it was rebuilt, and a
    later diff against the parent would otherwise read every dropped comment as an edit somebody made.
    """
    template = _split(from_pipeline, "id", "config_sha256")
    parent = _split(from_run, "input_digest", "record_sha256")
    if parent is not None and forked_at:
        parent["forked_at"] = forked_at
    if parent is not None and rebuilt_from_record:
        parent["rebuilt_from_record"] = rebuilt_from_record
    if template is None and parent is None:
        return None
    out: dict = {}
    if template is not None:
        out["template"] = template
    if parent is not None:
        out["parent_run"] = parent
    return out
