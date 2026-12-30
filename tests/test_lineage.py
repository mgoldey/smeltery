"""Where a run came from: the `results.lineage` block, and what it must not disturb."""

from __future__ import annotations

from smeltery import lineage


def test_an_id_alone_and_an_id_with_its_hash_both_parse():
    """The hash is optional because the id already answers "which one". A launcher that cannot read the hash should
    still be able to say that much, rather than record nothing."""
    assert lineage.block("abc123", None) == {"template": {"id": "abc123"}}
    assert lineage.block("abc123:deadbeef", None) == {"template": {"id": "abc123", "config_sha256": "deadbeef"}}
    assert lineage.block(None, "d00d") == {"parent_run": {"input_digest": "d00d"}}
    assert lineage.block(None, "d00d:f00d") == {"parent_run": {"input_digest": "d00d", "record_sha256": "f00d"}}
    assert lineage.block("abc:1", "d00d:2") == {
        "template": {"id": "abc", "config_sha256": "1"},
        "parent_run": {"input_digest": "d00d", "record_sha256": "2"},
    }


def test_a_run_from_no_pipeline_records_nothing_rather_than_an_empty_block():
    """A run launched by hand came from no pipeline. That is a different fact from a run whose pipeline could not
    be named, and an empty object would read as the second, so there is no block at all."""
    assert lineage.block(None, None) is None
    assert lineage.block("", "") is None
    assert lineage.block(":deadbeef", None) is None, "a hash with no id names nothing"


def test_a_fork_does_not_invalidate_its_parents_analyses():
    """`reuse.visible_digest` hashes `results` to decide what an analysis could read when it started. An analysis
    reads the same numbers whether the run was forked from another or launched by hand, so lineage is left out of
    that hash: keeping it would give two otherwise identical runs two different keys, and every analysis of the
    parent would be invalidated by the act of forking it."""
    from types import SimpleNamespace

    from smeltery import reuse

    results = {"paired_ddE": {"4-F": {"mean": 0.16, "sem": 0.19}}, "cut": {"survivors": ["4-F"]}}
    plain = SimpleNamespace(inputs={"floor": 0.0}, tiers={}, results=dict(results))
    forked = SimpleNamespace(
        inputs={"floor": 0.0},
        tiers={},
        results={**results, "lineage": {"template": {"id": "abc"}, "parent_run": {"input_digest": "d00d"}}},
    )
    assert reuse.visible_digest(plain) == reuse.visible_digest(forked)


def test_the_contract_lists_it_so_an_imported_record_reports_it_missing():
    """`not_recorded` is built from `CONTRACT_KEYS`, so a record brought in from elsewhere says which contract keys
    it lacks. A key absent from that tuple is one no reader is ever told about."""
    from smeltery.bench.importers import CONTRACT_KEYS

    assert "lineage" in CONTRACT_KEYS


def test_the_fork_time_rides_on_the_parent_and_is_dropped_without_one():
    """A time is a time for something. With no parent run there is nothing for it to be the time of, so it is
    dropped rather than left floating on a block that names only a pipeline."""
    assert lineage.block(None, "d00d", "2026-12-25T06:00:00+00:00") == {
        "parent_run": {"input_digest": "d00d", "forked_at": "2026-12-25T06:00:00+00:00"}
    }
    assert lineage.block("abc", None, "2026-12-25T06:00:00+00:00") == {"template": {"id": "abc"}}


def test_the_fork_time_does_not_move_an_analysis_key():
    """The reason `forked_at` can live in `results` at all. A wall clock there would ordinarily give two otherwise
    identical runs two keys, but `lineage` is excluded from `visible_digest` outright, and the exclusion covers the
    time with everything else. Without this, forking a run would invalidate every analysis of its parent."""
    from types import SimpleNamespace

    from smeltery import reuse

    results = {"paired_ddE": {"4-F": {"mean": 0.16}}}
    plain = SimpleNamespace(inputs={}, tiers={}, results=dict(results))
    forked = SimpleNamespace(
        inputs={},
        tiers={},
        results={
            **results,
            "lineage": {"parent_run": {"input_digest": "d00d", "forked_at": "2026-12-25T06:00:00+00:00"}},
        },
    )
    assert reuse.visible_digest(plain) == reuse.visible_digest(forked)


def test_the_parent_run_is_an_input_in_the_core_record():
    """A reader walking `data[]` for what a run consumed should find the parent there, without having to know that
    lineage exists. The name is derived from the digest, since the parent's own file name is not recorded and the
    entry is identified by its sha256."""
    from smeltery.core_record import data

    legacy = {
        "results": {
            "config": {"file": "config.toml", "sha256": "c0ffee", "inputs": {}},
            "lineage": {"parent_run": {"input_digest": "deadbeefcafe0000", "record_sha256": "aa" * 32}},
        }
    }
    rows = data(legacy, "run-abc123def456.json", "bb" * 32)
    parent = [r for r in rows if r["sha256"] == "aa" * 32]
    assert parent == [{"name": "run-deadbeefcafe.json", "sha256": "aa" * 32, "role": "input"}]
    assert rows[-1]["role"] == "output", "the record itself stays last"


def test_a_run_from_no_parent_adds_nothing_to_the_core_record_inputs():
    """A run launched by hand has no parent, and `data[]` must not gain an entry for one."""
    from smeltery.core_record import data

    legacy = {"results": {"config": {"file": "config.toml", "sha256": "c0ffee", "inputs": {}}}}
    rows = data(legacy, "run-abc.json", "bb" * 32)
    assert [r["name"] for r in rows] == ["config.toml", "run-abc.json"]


def test_a_rebuild_is_recorded_on_the_parent_and_dropped_where_there_is_no_parent():
    """A rebuild is a property of the fork, so it belongs beside the run that was forked from.

    It has to be recorded rather than worked out later: the rebuilt config is a real file with real settings, so
    nothing in its text says it was rebuilt, and without this a diff against the parent reads every comment the
    rebuild dropped as an edit somebody made.
    """
    from smeltery.lineage import block

    out = block("p:1", "d:2", "2026-01-01T00:00:00", "rebuilt from the record, which drops its comments")
    assert out is not None
    assert out["parent_run"]["rebuilt_from_record"] == "rebuilt from the record, which drops its comments"
    # No parent, no fork: a note about a rebuild with nothing to have been rebuilt from says less than nothing,
    # exactly as `forked_at` is dropped in the same case.
    only_template = block("p:1", None, None, "rebuilt from the record")
    assert only_template == {"template": {"id": "p", "config_sha256": "1"}}
    assert block(None, None, None, "rebuilt from the record") is None
