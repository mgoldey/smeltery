import hashlib

import pytest

from bench.contracts.base import PortContract
from smeltery.bench.adapters.pipeline_store import FilesystemPipelineStore
from smeltery.bench.ports import PipelineStore, StaleWrite


class PipelineStoreContract(PortContract):
    port = PipelineStore

    @classmethod
    def adapters(cls):
        return [("FilesystemPipelineStore", lambda tmp: FilesystemPipelineStore(tmp))]


@pytest.fixture(params=PipelineStoreContract.adapters(), ids=[n for n, _ in PipelineStoreContract.adapters()])
def store(request, bench_tmp):
    return request.param[1](bench_tmp)


def test_it_satisfies_the_port(store):
    assert isinstance(store, PipelineStore)


def test_create_then_get_round_trips_text_and_hash(store):
    made = store.create("cdk2", 'campaign = "x"\n', {})
    got = store.get("cdk2")
    assert got.text == 'campaign = "x"\n' == made.text
    assert got.sha256 == hashlib.sha256(b'campaign = "x"\n').hexdigest()
    assert (got.folder / "config.toml").read_text() == got.text
    assert store.list() == ["cdk2"]


def test_put_with_the_current_hash_replaces_the_text(store):
    a = store.create("p", "a = 1\n", {})
    b = store.put("p", "a = 2\n", a.sha256)
    assert b.sha256 != a.sha256 and store.get("p").text == "a = 2\n"


def test_a_stale_write_is_refused_and_changes_nothing(store):
    a = store.create("p", "a = 1\n", {})
    store.put("p", "a = 2\n", a.sha256)
    with pytest.raises(StaleWrite):
        store.put("p", "a = 3\n", a.sha256)
    with pytest.raises(StaleWrite):
        store.put("p", "a = 3\n", None)
    assert store.get("p").text == "a = 2\n"


def test_names_are_validated(store):
    for bad in ("", "A", "-x", "a/b", "..", "a b", "x" * 65, "a.b"):
        with pytest.raises(ValueError):
            store.create(bad, "", {})
        with pytest.raises(ValueError):
            store.get(bad)
    store.create("a0_-z", "", {})
    store.create("x" * 64, "", {})


def test_an_unknown_pipeline_is_a_key_error_and_a_taken_name_is_refused(store):
    with pytest.raises(KeyError):
        store.get("nope")
    with pytest.raises(KeyError):
        store.put("nope", "", None)
    store.create("p", "", {})
    with pytest.raises(FileExistsError):
        store.create("p", "other", {})
    assert store.get("p").text == ""


def test_create_copies_input_files_at_their_relative_paths(store, tmp_path):
    src = tmp_path / "elsewhere.pdb"
    src.write_text("ATOM\n")
    got = store.create("p", "", {"inputs/abc.pdb": src})
    assert (got.folder / "inputs" / "abc.pdb").read_text() == "ATOM\n"


def test_create_refuses_a_path_that_leaves_the_folder_and_leaves_nothing_behind(store, tmp_path):
    src = tmp_path / "f"
    src.write_text("x")
    for rel in ("../escape", "/abs", "config.toml"):
        with pytest.raises(ValueError):
            store.create("p", "", {rel: src})
    assert store.list() == []
    store.create("p", "", {})  # the name was not consumed by the failures


def test_crlf_and_non_ascii_text_keeps_its_hash_across_put_and_get(store):
    text = 'note = "ΔE"\r\nx = 1\r\n'
    a = store.create("p", text, {})
    got = store.get("p")
    assert (got.text, got.sha256) == (text, a.sha256)
    b = store.put("p", text + "y = 2\r\n", a.sha256)
    got = store.get("p")
    assert (got.text, got.sha256) == (text + "y = 2\r\n", b.sha256)
    store.put("p", "z = 1\n", got.sha256)


def test_add_file_stores_bytes_in_the_folder_and_returns_the_relative_name(store):
    store.create("p", "a = 1\n", {})
    rel = store.add_file("p", "receptor.pdb", b"ATOM\n")
    assert rel == "receptor.pdb"
    assert (store.get("p").folder / rel).read_bytes() == b"ATOM\n"
    assert store.add_file("p", "receptor.pdb", b"ATOM\n") == "receptor.pdb"  # same bytes: the same file
    other = store.add_file("p", "receptor.pdb", b"HETATM\n")  # different bytes never overwrite
    assert other != "receptor.pdb" and other.endswith(".pdb")
    assert (store.get("p").folder / "receptor.pdb").read_bytes() == b"ATOM\n"
    listed = store.files("p")
    assert sorted(f.name for f in listed) == sorted(["receptor.pdb", other])
    first = next(f for f in listed if f.name == "receptor.pdb")
    assert (first.size, first.sha256) == (5, hashlib.sha256(b"ATOM\n").hexdigest())
    assert [f.mtime for f in listed] == sorted((f.mtime for f in listed), reverse=True)


def test_add_file_refuses_names_that_leave_the_folder_or_replace_the_config(store):
    store.create("p", "a = 1\n", {})
    for bad in ("../x.pdb", "a/b.pdb", "config.toml", "", ".hidden.pdb"):
        with pytest.raises(ValueError):
            store.add_file("p", bad, b"x")
    with pytest.raises(KeyError):
        store.add_file("nope", "x.pdb", b"x")


def test_add_file_takes_the_names_browsers_actually_hand_over(store):
    # A structure downloaded in a browser is often "7lcj (1).pdb" or "my protein.pdb"; refusing those would
    # leave the picker with no way forward but renaming the file on disk.
    store.create("p", "a = 1\n", {})
    for ok in ("7lcj (1).pdb", "my protein.pdb", "4-F analogue.pqr", "A+B.pdbqt"):
        assert store.add_file("p", ok, ok.encode()) == ok
        assert (store.get("p").folder / ok).read_bytes() == ok.encode()


def test_rename_moves_the_folder_and_its_files(store):
    store.create("a", "x = 1\n", {})
    store.add_file("a", "r.pdb", b"data")
    got = store.rename("a", "b")
    assert got.name == "b" and store.list() == ["b"]
    assert (got.folder / "r.pdb").read_bytes() == b"data"


def test_clone_copies_inputs_but_not_preview_and_leaves_the_source(store):
    src = store.create("a", "x = 1\n", {})
    store.add_file("a", "r.pdb", b"data")
    (src.folder / "preview").mkdir()
    (src.folder / "preview" / "p.json").write_text("{}")
    got = store.clone("a", "b")
    assert sorted(store.list()) == ["a", "b"]
    assert (got.folder / "r.pdb").read_bytes() == b"data" and not (got.folder / "preview").exists()
    assert (src.folder / "preview" / "p.json").exists()


def test_rename_and_clone_errors(store):
    store.create("a", "", {})
    store.create("b", "", {})
    for op in (store.rename, store.clone):
        with pytest.raises(FileExistsError):
            op("a", "b")
        with pytest.raises(KeyError):
            op("nope", "c")
        with pytest.raises(ValueError):
            op("a", "../x")
    assert sorted(store.list()) == ["a", "b"]


# ---- identity that outlives the name -----------------------------------------------------------------------


def test_a_pipeline_has_an_id_that_survives_a_rename(store):
    """A run record must not have to name a folder the user may rename, so a pipeline carries an id instead. A
    rename moves the folder, and the id moves with it, which is the whole point of keeping it in the folder."""
    made = store.create("cdk2", 'campaign = "x"\n', {})
    assert made.pipeline_id and store.get("cdk2").pipeline_id == made.pipeline_id

    renamed = store.rename("cdk2", "cdk2-v2")
    assert renamed.pipeline_id == made.pipeline_id
    assert store.get("cdk2-v2").pipeline_id == made.pipeline_id

    edited = store.put("cdk2-v2", "a = 2\n", renamed.sha256)
    assert edited.pipeline_id == made.pipeline_id, "editing the config does not make it another pipeline"


def test_a_clone_is_another_pipeline_and_gets_its_own_id(store):
    """Two pipelines are two things however alike they start: a run launched from the copy must not report the
    original's id, or a diff between them would compare a pipeline with itself."""
    a = store.create("p", 'campaign = "x"\n', {})
    b = store.clone("p", "q")
    assert b.pipeline_id and b.pipeline_id != a.pipeline_id
    assert store.get("p").pipeline_id == a.pipeline_id, "the source keeps its own"


def test_a_pipeline_from_before_ids_adopts_one_and_keeps_it(store):
    """Every pipeline in a workspace today predates this, so reading one mints its id rather than failing or
    returning None. The id is written down at that moment, so the next read is the same id and not a new one."""
    made = store.create("p", 'campaign = "x"\n', {})
    (made.folder / ".lineage.json").unlink()  # as a pipeline made before the sidecar existed

    first = store.get("p").pipeline_id
    assert first
    assert store.get("p").pipeline_id == first, "adopted once, not re-minted on every read"


def test_the_run_a_pipeline_was_built_from_is_recorded_and_travels_with_it(store):
    """`from_run` was a request parameter and was written down nowhere, so no run pointed at its parent. A pipeline
    built from a run now records it, a rename keeps it, and a clone keeps it too: the config did come from that run.
    """
    parent = {"input_digest": "abc123", "record_sha256": "def456"}
    made = store.create("p", 'campaign = "x"\n', {}, parent)
    assert made.parent_run == parent == store.get("p").parent_run

    assert store.rename("p", "p2").parent_run == parent
    copy = store.clone("p2", "p3")
    assert copy.parent_run == parent and copy.pipeline_id != made.pipeline_id

    assert store.create("fresh", "a = 1\n", {}).parent_run is None


def test_an_upload_cannot_overwrite_the_identity_and_it_is_not_an_input(store):
    """The sidecar is a dotfile, which `FILENAME` rejects, so no upload can take its name; and `files()` lists the
    pipeline's inputs, which it is not."""
    store.create("p", 'campaign = "x"\n', {})
    with pytest.raises(ValueError, match="plain name"):
        store.add_file("p", ".lineage.json", b"{}")
    store.add_file("p", "receptor.pdb", b"ATOM\n")
    assert [f.name for f in store.files("p")] == ["receptor.pdb"]
