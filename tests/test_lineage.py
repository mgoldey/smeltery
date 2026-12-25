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
