"""A run directory carries its config and every input file it read (Task 1.3)."""

import hashlib
import json
import pathlib
import shutil
import tomllib

import pytest

from smeltery.cli import main
from smeltery.run_inputs import INPUT_PATHS, stage_inputs

ROOT = pathlib.Path(__file__).resolve().parent.parent
DECISIONS = '{"campaign": "t", "decisions": []}\n'

CFG = """# keep me
campaign = "t"
parent = "benzoic"

[candidates]
benzoic = "OC(=O)c1ccccc1"
4-F = "OC(=O)c1ccc(F)cc1"

[pocket]
file = "{pocket}"  # the pocket

{structure}
[field_clash]
enabled = false  # a tiny toy pocket; these tests are about staging, not the clash

[cut]
keep = 1
floor = 0.0
"""


def _write(tmp_path, structure=""):
    """A project folder: config `c.toml` beside `data/p.pqr`, a real (tiny) pocket so `--plan` can build."""
    src = tmp_path / "proj"
    (src / "data").mkdir(parents=True)
    shutil.copyfile(ROOT / "tests" / "data" / "gly3.pqr", src / "data" / "p.pqr")
    cfg = src / "c.toml"
    cfg.write_text(CFG.format(pocket="data/p.pqr", structure=structure))
    return src, cfg


def test_the_input_paths_are_the_ones_the_run_reads():
    assert INPUT_PATHS == (
        ("structure", "spec"),
        ("pocket", "file"),
        ("docking", "receptor"),
        ("calibration", "reference"),
        ("baseline", "labels"),
        ("baseline", "mmgbsa_file"),
        ("bound_pose", "file"),
        # `[given_poses] file` is the SDF of supplied conformers; it is staged like any other input
        # path so a run records the geometry it was given, not just the name of a file on disk.
        ("given_poses", "file"),
        ("decisions", "file"),
        ("generation", "file"),
        ("benchmark", "set"),  # the workflows' (smeltery.workflows)
        ("refine", "start"),
        ("reaction", "reactant"),
        ("reaction", "product"),
        ("catalyst", "molecule"),
        ("catalyst", "reactant"),
        ("catalyst", "product"),
    )


def test_a_pdb_id_is_left_alone_and_comments_survive_staging(tmp_path):
    src, cfg = _write(tmp_path, '[structure]\nspec = "5R83"\n')
    text, staged = stage_inputs(cfg.read_text(), src, tmp_path / "out")
    assert tomllib.loads(text)["structure"]["spec"] == "5R83"
    assert "structure.spec" not in staged
    assert "# keep me" in text and "# the pocket" in text
    assert tomllib.loads(text)["pocket"]["file"].startswith("inputs/")


def test_a_relative_path_resolves_against_the_config_dir_not_the_cwd(tmp_path, monkeypatch):
    src, cfg = _write(tmp_path)
    monkeypatch.chdir(tmp_path)
    _, staged = stage_inputs(cfg.read_text(), src, tmp_path / "out")
    assert list(staged) == ["pocket.file"]
    assert (tmp_path / "out" / staged["pocket.file"]["copy"]).read_bytes() == (src / "data" / "p.pqr").read_bytes()


def test_the_record_names_each_input_by_sha256(tmp_path):
    src, cfg = _write(tmp_path)
    out = tmp_path / "out"
    assert main(["run", str(cfg), "--plan", "--out", str(out)]) == 0
    staged = (out / "config.toml").read_text()
    info = stage_inputs(staged, out, out)[1]  # staging a staged config is a no-op that still names its inputs
    want = hashlib.sha256((src / "data" / "p.pqr").read_bytes()).hexdigest()
    assert info["pocket.file"]["sha256"] == want
    assert info["pocket.file"]["copy"] == f"inputs/{want}/p.pqr"  # hash directory, original basename


def test_the_run_record_holds_the_config_entry(tmp_path):
    from smeltery.cli import _stage_config

    src, cfg = _write(tmp_path)
    out = tmp_path / "out"
    dest, entry = _stage_config(cfg, out)
    want = hashlib.sha256(dest.read_bytes()).hexdigest()
    assert entry["file"] == "config.toml" and entry["sha256"] == want
    assert entry["inputs"]["pocket.file"]["source"] == "data/p.pqr"
    json.dumps(entry)


def test_without_out_nothing_is_staged(tmp_path, monkeypatch):
    src, cfg = _write(tmp_path)
    monkeypatch.chdir(tmp_path)
    assert main(["run", str(cfg), "--plan"]) == 0
    assert not (tmp_path / "out").exists()


def test_a_run_directory_reruns_after_the_original_inputs_move(tmp_path):
    src, cfg = _write(tmp_path)
    out = tmp_path / "out"
    assert main(["run", str(cfg), "--plan", "--out", str(out)]) == 0
    staged = (out / "config.toml").read_text()
    assert "data/p.pqr" not in staged and "inputs/" in staged
    shutil.move(str(src), str(tmp_path / "gone"))
    shutil.move(str(out), str(tmp_path / "moved"))
    assert main(["run", str(tmp_path / "moved" / "config.toml"), "--plan"]) == 0


def test_the_docking_example_stages_its_relative_paths(tmp_path):
    """Data source: examples/mwe_docking.toml's own `../tests/data/...` paths. Staging only: building the docking
    plan needs the docking extra, so this does not run it."""
    ex = ROOT / "examples" / "mwe_docking.toml"
    text, staged = stage_inputs(ex.read_text(), ex.parent, tmp_path / "out")
    assert "../tests" not in text and "inputs/" in text
    assert set(staged) == {"docking.receptor", "pocket.file"}


def test_a_staged_value_that_did_not_take_is_refused(tmp_path, monkeypatch):
    src, cfg = _write(tmp_path)
    # Patched where it is defined: staging calls `config_text.set_value` through the module.
    import smeltery.config_text as ct

    monkeypatch.setattr(ct, "set_value", lambda text, dotted, value: text)
    with pytest.raises(ValueError):
        stage_inputs(cfg.read_text(), src, tmp_path / "out")


def test_a_full_run_records_the_config_entry_in_results(tmp_path, monkeypatch):
    """The SCFs are stubbed: what is checked is that `main` hands `write_outputs` a record carrying the entry."""
    import smeltery.cli as cli
    from smeltery.record import RunRecord

    src, cfg = _write(tmp_path)
    seen = {}
    monkeypatch.setattr(cli, "run_plan", lambda plan, **kw: (RunRecord("t", {}, {}, {}), {}))
    monkeypatch.setattr(cli, "write_outputs", lambda plan, rec, out: seen.setdefault("rec", rec) and out / "r.json")
    monkeypatch.setattr(cli, "format_table", lambda plan, out: "")
    assert main(["run", str(cfg), "--out", str(tmp_path / "out")]) == 0
    entry = seen["rec"].results["config"]
    staged = (tmp_path / "out" / "config.toml").read_bytes()
    assert entry["file"] == "config.toml" and entry["sha256"] == hashlib.sha256(staged).hexdigest()
    assert set(entry["inputs"]) == {"pocket.file"}


def _digest(path):
    from smeltery.cli import build_plan, load_config
    from smeltery.record import RunRecord

    plan = build_plan(load_config(path))
    return RunRecord(plan.cfg["campaign"], plan.inputs, plan.tiers, {}).input_digest


def test_staging_keeps_the_original_basename_under_a_hash_directory(tmp_path):
    src, cfg = _write(tmp_path)
    text, staged = stage_inputs(cfg.read_text(), src, tmp_path / "out")
    want = hashlib.sha256((src / "data" / "p.pqr").read_bytes()).hexdigest()
    assert tomllib.loads(text)["pocket"]["file"] == f"inputs/{want}/p.pqr"
    assert staged["pocket.file"]["copy"] == f"inputs/{want}/p.pqr"
    again, _ = stage_inputs(text, tmp_path / "out", tmp_path / "out")  # re-staging copies nothing, keeps the source
    assert again == text
    assert len(list((tmp_path / "out" / "inputs").rglob("p.pqr"))) == 1
    assert (
        json.loads((tmp_path / "out" / "inputs" / "manifest.json").read_text())[f"inputs/{want}/p.pqr"]["source"]
        == "data/p.pqr"
    )


def test_staging_does_not_change_the_input_digest(tmp_path):
    src, cfg = _write(tmp_path)
    out = tmp_path / "out"
    assert main(["run", str(cfg), "--plan", "--out", str(out)]) == 0
    assert _digest(cfg) == _digest(out / "config.toml")


def test_staging_does_not_change_the_docking_example_digest(tmp_path):
    """Data source: examples/mwe_docking.toml with its own files; the plan docks (vina, meeko, pdb2pqr30)."""
    pytest.importorskip("vina")
    ex = ROOT / "examples" / "mwe_docking.toml"
    out = tmp_path / "out"
    assert main(["run", str(ex), "--plan", "--out", str(out)]) == 0
    assert _digest(ex) == _digest(out / "config.toml")


def test_a_generation_file_is_staged_into_the_run_so_it_replays_from_its_own_directory(tmp_path):
    """`[generation] file` is an input like `[decisions] file`: copied by hash, the staged config points at the copy."""
    src, cfg = _write(tmp_path)
    (src / "data" / "gen.json").write_text(json.dumps({"generator": "fake", "n_in": 1}))
    cfg.write_text(cfg.read_text() + '\n[generation]\nfile = "data/gen.json"\n')
    text, staged = stage_inputs(cfg.read_text(), src, tmp_path / "out")
    want = hashlib.sha256((src / "data" / "gen.json").read_bytes()).hexdigest()
    assert staged["generation.file"]["sha256"] == want
    assert tomllib.loads(text)["generation"]["file"] == f"inputs/{want}/gen.json"
    assert (tmp_path / "out" / staged["generation.file"]["copy"]).read_bytes() == (
        src / "data" / "gen.json"
    ).read_bytes()


def test_staging_refuses_to_replace_the_config_a_record_says_it_ran_with(tmp_path):
    """A record names its config by hashing the copy beside it, so replacing those bytes makes the record wrong.

    Nothing afterwards can tell: the record's hash and the file on disk simply disagree, with no way to say which
    was the run. The in-process launch path refused a directory holding a record, but `smeltery run --out` reached
    `write_staged` directly, so the guard belongs here, where every caller passes.
    """
    from smeltery.config import OutGuardRefused
    from smeltery.run_inputs import write_staged

    out = tmp_path / "out"
    out.mkdir()
    first = 'campaign = "x"\n'
    dest, staged, _ = write_staged(first, tmp_path, out)
    sha = hashlib.sha256(dest.read_bytes()).hexdigest()
    (out / "run-abc123.json").write_text(
        json.dumps({"results": {"config": {"file": "config.toml", "sha256": sha}}}), encoding="utf-8"
    )

    # The same bytes again are not a change, so a relaunch of an unchanged config still works.
    write_staged(first, tmp_path, out)
    assert dest.read_text(encoding="utf-8") == staged

    with pytest.raises(OutGuardRefused, match="run-abc123.json"):
        write_staged('campaign = "y"\n', tmp_path, out)
    assert dest.read_text(encoding="utf-8") == staged, "the config the record names is untouched"


def test_a_record_that_names_another_config_or_cannot_be_read_does_not_block_staging(tmp_path):
    """Only a record naming THESE bytes is a reason to refuse. One that cannot be parsed is passed over rather than
    guessed about, because refusing on an unreadable file would make any stray JSON in a directory a blocker."""
    from smeltery.run_inputs import write_staged

    out = tmp_path / "out"
    out.mkdir()
    write_staged('campaign = "x"\n', tmp_path, out)
    (out / "run-broken.json").write_text("not json", encoding="utf-8")
    (out / "run-other.json").write_text(
        json.dumps({"results": {"config": {"file": "config.toml", "sha256": "0" * 64}}}), encoding="utf-8"
    )
    dest, staged, _ = write_staged('campaign = "y"\n', tmp_path, out)
    assert dest.read_text(encoding="utf-8") == staged
