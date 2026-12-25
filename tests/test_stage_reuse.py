"""Stage reuse (`smeltery.reuse`): a resubmitted campaign reuses the stages an identical earlier run completed.

Everything runs on the fake engine (`tests/fake_ferric.py`): every SCF it completes is a line in `calls.jsonl`, so
"nothing was recomputed" is a count of zero, not an inference from timings. Its build stamp (`ferric.__build__`) is
the test's to set, which is how a different or a dirty ferric build is simulated.
"""

from __future__ import annotations

import json
import multiprocessing
import os
import sys
import time
from pathlib import Path

import fake_ferric
import pytest
from golden_path import results_without_timing
from test_cli import SMALL

from smeltery import reuse, scf_reuse
from smeltery.cli import main

BUILD = {"git_sha": "a" * 40, "dirty": False}
RECHECK = "\n[recheck]\nscale = 1.0\n"
N_SCFS = 18  # SMALL: 3 candidates x 3 poses x (vacuum + field)


class Engine:
    """The fake engine's controls and its call log."""

    def __init__(self, d: Path) -> None:
        self.dir = d
        self.cfg: dict = {"rules": {}, "dir": str(d), "build": dict(BUILD), "register_recheck": True}
        self.save()

    def save(self) -> None:
        (self.dir / "cfg.json").write_text(json.dumps(self.cfg))

    def set(self, **kw) -> None:
        self.cfg.update(kw)
        self.save()

    def calls(self) -> list[dict]:
        p = self.dir / "calls.jsonl"
        return [json.loads(x) for x in p.read_text().splitlines()] if p.is_file() else []

    def reset(self) -> None:
        (self.dir / "calls.jsonl").unlink(missing_ok=True)

    def measurement_calls(self) -> int:
        return sum(1 for c in self.calls() if not c["label"].endswith("recheck"))

    def recheck_calls(self) -> int:
        return sum(1 for c in self.calls() if c["label"].endswith("recheck"))


@pytest.fixture
def engine(tmp_path, monkeypatch):
    d = tmp_path / "engine"
    d.mkdir()
    monkeypatch.setenv("FAKE_FERRIC", str(d / "cfg.json"))
    monkeypatch.setitem(sys.modules, "ferric", fake_ferric.make())
    return Engine(d)


@pytest.fixture
def recheck():
    from smeltery.methods import unregister

    spec = fake_ferric.register_recheck()
    yield spec
    unregister(spec.key)


def _config(tmp_path: Path, text: str, name: str = "c.toml") -> Path:
    p = tmp_path / name
    p.write_text(text)
    return p


def _run(cfg: Path, out: Path, store: Path, *extra: str) -> int:
    return main(["run", str(cfg), "--out", str(out), "--stage-cache", str(store), *extra])


def _record(out: Path) -> dict:
    (path,) = out.glob("run-*.json")
    return json.loads(path.read_text())


def _stages(out: Path) -> dict[str, dict]:
    return {e["stage"]: e for e in _record(out)["results"]["reuse"]["stages"]}


def _without_provenance(rec: dict) -> dict:
    """The record without what a reused run may differ in: reuse provenance, timestamps, wall-clock seconds."""
    rec = {k: v for k, v in rec.items() if k not in ("record_sha256", "started_utc")}
    results = results_without_timing(rec["results"])
    results["reuse"] = {
        **{k: v for k, v in results["reuse"].items() if k != "scf"},  # per-SCF reuse: what this run took, from where
        "reused": None,
        "stages": [
            # `published` is this run's own write, like `reused`: a run that served a stage never wrote one
            {k: v for k, v in e.items() if k not in ("reused", "reused_from", "published")}
            for e in results["reuse"]["stages"]
        ],
    }
    return {**rec, "results": results}


# ---- identical resubmission ------------------------------------------------------------------------------------


def test_an_identical_resubmission_reuses_every_stage_and_runs_no_scf(tmp_path, engine, capsys):
    cfg, store = _config(tmp_path, SMALL.format(floor=0.0)), tmp_path / "store"
    assert _run(cfg, tmp_path / "a", store) == 0
    assert engine.measurement_calls() == N_SCFS
    engine.reset()
    capsys.readouterr()

    assert _run(cfg, tmp_path / "b", store) == 0
    assert engine.calls() == []  # not one SCF
    printed = capsys.readouterr().out
    assert "reused stage field_interaction" in printed and "stages reused: 1 of 1 reusable" in printed

    a, b = _record(tmp_path / "a"), _record(tmp_path / "b")
    assert a["input_digest"] == b["input_digest"]
    stage = _stages(tmp_path / "b")["field_interaction"]
    assert stage["reused"] is True and stage["cacheable"] is True
    assert stage["reused_from"]["run_dir"] == str(tmp_path / "a") and stage["reused_from"]["digest"] == stage["digest"]
    assert _stages(tmp_path / "a")["field_interaction"]["reused"] is False
    # identical except the reuse provenance and the clock
    assert _without_provenance(a) == _without_provenance(b)
    assert (tmp_path / "a" / "calcs.jsonl").read_bytes() == (tmp_path / "b" / "calcs.jsonl").read_bytes()
    for sdf in (tmp_path / "a" / "poses").iterdir():
        assert sdf.read_bytes() == (tmp_path / "b" / "poses" / sdf.name).read_bytes()
    # nothing of the run's progress is left behind once the record is written
    assert not (tmp_path / "b" / reuse.PROGRESS).exists()


def test_the_core_record_and_its_step_say_which_stage_was_reused_and_from_where(tmp_path, engine):
    schema = pytest.importorskip("attestation_schema")
    cfg, store = _config(tmp_path, SMALL.format(floor=0.0)), tmp_path / "store"
    assert _run(cfg, tmp_path / "a", store) == 0
    assert _run(cfg, tmp_path / "b", store) == 0
    ca, cb = schema.read(tmp_path / "a"), schema.read(tmp_path / "b")
    assert ca.metrics == cb.metrics  # core metrics unchanged
    assert (ca.run_id, ca.status, ca.config) == (cb.run_id, cb.status, cb.config)
    ra, rb = ca.ext["smeltery"]["reuse"], cb.ext["smeltery"]["reuse"]
    assert (ra["reused"], rb["reused"]) == (0, 1)
    steps = sorted((tmp_path / "b" / "steps").glob("*-field_interaction/stage.json"))
    body = json.loads(steps[0].read_text())
    assert body["reuse"]["reused"] is True and body["reuse"]["reused_from"]["run_dir"] == str(tmp_path / "a")
    pre = json.loads(next((tmp_path / "b" / "steps").glob("*-poses/stage.json")).read_text())
    assert pre["reuse"]["reused"] is False and "recomputed every run" in pre["reuse"]["why"]


def test_recompute_runs_a_stage_again_and_keeps_the_entry_it_is_checked_against(tmp_path, engine, capsys):
    """Verifying a cached number means running the stage again and comparing. So `--recompute` has to do two
    things that pull against each other: decline to read the entry, and leave it exactly where it was, because an
    entry overwritten by the run that was meant to check it has not been checked at all."""
    cfg, store = _config(tmp_path, SMALL.format(floor=0.0)), tmp_path / "store"
    assert _run(cfg, tmp_path / "a", store) == 0
    key = _stages(tmp_path / "a")["field_interaction"]["digest"]
    (entry_path,) = (store / key[:2]).glob(f"{key}*.json")  # a traced entry is keyed beside its code manifest
    stored = entry_path.read_bytes()
    engine.reset()
    capsys.readouterr()

    assert _run(cfg, tmp_path / "b", store, "--recompute", "field_interaction") == 0
    assert engine.measurement_calls() == N_SCFS  # it ran, rather than being served

    stage = _stages(tmp_path / "b")["field_interaction"]
    assert stage["reused"] is False and stage["reused_from"] is None
    assert stage["recomputed"] is True  # run on purpose, which is not the same as a miss
    assert stage["cacheable"] is True  # the stage is cacheable; this run declined to read it
    assert "recomputed on purpose" in stage["why"]
    assert entry_path.read_bytes() == stored  # the entry under test is untouched

    # Nothing replaced it. `put` keeps the first complete entry under any one traced manifest, so the recompute
    # either found its own manifest already stored and wrote nothing, or stored beside the first under a manifest
    # of its own; which of the two depends on whether declining to serve the legs changed the set of smeltery
    # files that ran, and that varies with what is installed. Either way the entry under test survives, which is
    # the property the bypass needs, so the count is not the thing to assert.
    beside = sorted((store / key[:2]).glob(f"{key}*.json"))
    assert entry_path in beside
    assert stage["published"] in ("written", "already_present")

    # And the fresh measurement agrees with the stored one, which is the whole point of the exercise. The
    # comparison is on the timeless digest, not on `output_digest`: the stage's calc log carries each SCF's
    # `seconds`, so two identical measurements of the same geometry never share a plain output digest, and a
    # verification that compared those would report a difference every single time.
    first = _stages(tmp_path / "a")["field_interaction"]
    assert stage["output_digest_timeless"] == first["output_digest_timeless"]
    assert stage["output_digest"] != first["output_digest"]


def test_recompute_names_one_stage_and_leaves_the_others_served(tmp_path, engine):
    """A bypass that emptied the cache would be no cheaper than deleting the store."""
    cfg, store = _config(tmp_path, SMALL.format(floor=0.0)), tmp_path / "store"
    assert _run(cfg, tmp_path / "a", store) == 0
    engine.reset()
    assert _run(cfg, tmp_path / "b", store, "--recompute", "a_stage_that_does_not_exist") == 0
    assert engine.calls() == []  # named something else, so field_interaction was still served
    stage = _stages(tmp_path / "b")["field_interaction"]
    assert stage["reused"] is True and stage["recomputed"] is False


def test_without_the_flag_a_stage_says_it_was_not_recomputed(tmp_path, engine):
    """The field is on every entry, so a reader never has to treat its absence as either answer."""
    cfg, store = _config(tmp_path, SMALL.format(floor=0.0)), tmp_path / "store"
    assert _run(cfg, tmp_path / "a", store) == 0
    assert all(e["recomputed"] is False for e in _record(tmp_path / "a")["results"]["reuse"]["stages"])


def test_the_record_says_what_became_of_each_write_to_the_store(tmp_path, engine):
    """ "Stored for later" was not a thing the record could say. `put` returns False when an entry is already there
    and a failed link went to stderr and nowhere else, so a run whose store silently took nothing looked exactly
    like one whose store took everything. Each stage now carries what became of its own write."""
    cfg, store = _config(tmp_path, SMALL.format(floor=0.0)), tmp_path / "store"
    assert _run(cfg, tmp_path / "a", store) == 0
    first = [s for s in _record(tmp_path / "a")["results"]["reuse"]["stages"] if s.get("cacheable")]
    assert first and all(s["published"] == "written" for s in first), first

    # the second run finds the entry already there, which is not the same as having written it
    assert _run(cfg, tmp_path / "b", store) == 0
    again = [s for s in _record(tmp_path / "b")["results"]["reuse"]["stages"] if s.get("cacheable")]
    assert again and all(s["reused"] for s in again), again

    # a stage nothing can store says nothing about publishing, rather than claiming a write that never happened
    pre = [s for s in _record(tmp_path / "a")["results"]["reuse"]["stages"] if not s.get("cacheable")]
    assert pre and all(s.get("published") is None for s in pre), pre


def test_without_a_stage_store_the_record_keeps_its_shape(tmp_path, engine):
    cfg = _config(tmp_path, SMALL.format(floor=0.0))
    assert main(["run", str(cfg), "--out", str(tmp_path / "a")]) == 0
    assert "reuse" not in _record(tmp_path / "a")["results"]


# ---- invalidation ----------------------------------------------------------------------------------------------


def _change_id(change, text: str) -> str | None:
    """Which of the parametrized changes `change` is, by what it does to the config."""
    changed = change(text)
    if "energy_conv" in changed and "energy_conv" not in text:
        return "measurement"
    if "n_poses = 2" in changed:
        return "poses"
    return None


@pytest.mark.parametrize(
    "change, measured, rechecked",
    [
        # a later setting: the measurement is reused; the cut and everything after it are not
        (lambda t: t.replace("keep = 1", "keep = 2"), False, True),
        # the analysis's own setting: only it is recomputed
        (lambda t: t.replace("scale = 1.0", "scale = 2.0"), False, True),
        # the measurement's own setting: it and everything after it
        (lambda t: t + "\n[field_interaction]\nenergy_conv = 1e-9\n", True, True),
        # a stage before the measurement (the poses): the measurement's upstream changed
        (lambda t: t.replace("n_poses = 3", "n_poses = 2"), True, True),
        # nothing: everything reused
        (lambda t: t, False, False),
    ],
    ids=["cut", "analysis", "measurement", "poses", "nothing"],
)
def test_a_changed_setting_invalidates_its_stage_and_every_stage_after_it(
    tmp_path, engine, recheck, change, measured, rechecked
):
    text = SMALL.format(floor=0.0) + RECHECK
    store = tmp_path / "store"
    assert _run(_config(tmp_path, text), tmp_path / "a", store) == 0
    engine.reset()
    assert _run(_config(tmp_path, change(text), "d.toml"), tmp_path / "b", store) == 0
    if not measured:
        assert engine.measurement_calls() == 0
    # a recomputed measurement still takes every SCF leg an earlier run computed with the same molecule, field and
    # settings (smeltery.scf_reuse): a new setting of its own reruns them all
    which = _change_id(change, text)
    if which == "measurement":
        assert engine.measurement_calls() == N_SCFS
    elif which == "poses":  # 3 candidates x 2 poses x 2 legs at most; any pose that came out the same is reused
        assert engine.measurement_calls() <= 12
    assert (engine.recheck_calls() > 0) is rechecked
    a, b = _stages(tmp_path / "a"), _stages(tmp_path / "b")
    assert b["field_interaction"]["reused"] is (not measured)
    assert b["recheck"]["reused"] is (not rechecked)
    assert (a["field_interaction"]["digest"] == b["field_interaction"]["digest"]) is (not measured)
    assert (a["recheck"]["digest"] == b["recheck"]["digest"]) is (not rechecked)
    if not measured:  # what the measurement produced is the same bytes either way
        assert a["field_interaction"]["output_digest"] == b["field_interaction"]["output_digest"]


def test_a_different_ferric_build_invalidates(tmp_path, engine):
    cfg, store = _config(tmp_path, SMALL.format(floor=0.0)), tmp_path / "store"
    assert _run(cfg, tmp_path / "a", store) == 0
    engine.reset()
    engine.set(build={"git_sha": "b" * 40, "dirty": False})
    assert _run(cfg, tmp_path / "b", store) == 0
    assert engine.measurement_calls() == N_SCFS
    assert _stages(tmp_path / "b")["field_interaction"]["reused"] is False
    assert len(_entries(store)) == 2  # one measurement per build
    assert len(_legs(store)) == 2 * N_SCFS  # and every SCF leg once per build


def test_a_dirty_build_is_never_reused_nor_stored(tmp_path, engine, capsys):
    engine.set(build={"git_sha": "a" * 40, "dirty": True})
    cfg, store = _config(tmp_path, SMALL.format(floor=0.0)), tmp_path / "store"
    assert _run(cfg, tmp_path / "a", store) == 0
    engine.reset()
    assert _run(cfg, tmp_path / "b", store) == 0
    assert engine.measurement_calls() == N_SCFS
    assert not list(store.rglob("*.json"))
    rec = _record(tmp_path / "b")["results"]["reuse"]
    assert rec["enabled"] is False and "dirty" in rec["why_not"]
    assert "stage reuse off" in capsys.readouterr().out


# ---- the store -------------------------------------------------------------------------------------------------


def _entries(store: Path) -> list[Path]:
    """The stage entries (`<k[:2]>/<k>.json`), not the SCF legs in `scf/`."""
    return sorted(store.glob("??/*.json"))


def _legs(store: Path) -> list[Path]:
    return sorted((store / scf_reuse.SCF_DIR).rglob("*.json"))


@pytest.mark.parametrize("damage", ["output", "truncated", "key"])
def test_a_corrupted_entry_is_detected_by_digest_and_recomputed(tmp_path, engine, capsys, damage):
    cfg, store = _config(tmp_path, SMALL.format(floor=0.0)), tmp_path / "store"
    assert _run(cfg, tmp_path / "a", store) == 0
    (entry,) = _entries(store)
    doc = json.loads(entry.read_text())
    if damage == "output":  # one energy edited, its sha256 left as it was
        doc["output"]["calc_log"][0]["energy_hartree"] += 1.0
        entry.write_text(json.dumps(doc))
    elif damage == "key":
        doc["key_doc"]["settings"]["basis"] = "6-31g"
        entry.write_text(json.dumps(doc))
    else:
        entry.write_bytes(entry.read_bytes()[:200])
    engine.reset()
    capsys.readouterr()
    assert _run(cfg, tmp_path / "b", store) == 0
    # the stage entry is not trusted; its SCFs come back leg by leg from their own (intact) entries
    assert engine.measurement_calls() == 0
    assert _record(tmp_path / "b")["results"]["reuse"]["scf"]["reused"] == N_SCFS
    assert "is corrupt" in capsys.readouterr().err
    assert list(store.rglob("*.corrupt-*"))  # set aside, not deleted: someone may want to see it
    assert _stages(tmp_path / "b")["field_interaction"]["reused"] is False
    assert _record(tmp_path / "a")["results"]["per_pose"] == _record(tmp_path / "b")["results"]["per_pose"]
    engine.reset()
    assert _run(cfg, tmp_path / "c", store) == 0  # the recomputed entry replaced it, and is reused
    assert engine.calls() == []


def _hammer(root: str, key: str, doc: dict, n: int, seen) -> None:
    store = reuse.StageStore(root)
    for i in range(n):
        store.put(key, doc, "s", {"v": list(range(200)), "i": 0}, {"run_id": str(os.getpid()), "i": i})
        got = store.get(key)
        seen.put(got is not None and got.output["v"] == list(range(200)))


def test_concurrent_writers_never_corrupt_the_store(tmp_path):
    doc = {"stage": "s", "kind": "measure", "upstream": "u", "settings": {}, "identity": {}}
    key = reuse.sha(doc)
    ctx = multiprocessing.get_context("fork")
    seen = ctx.Queue()
    procs = [ctx.Process(target=_hammer, args=(str(tmp_path), key, doc, 25, seen)) for _ in range(6)]
    for p in procs:
        p.start()
    for p in procs:
        p.join(60)
        assert p.exitcode == 0
    results = [seen.get(timeout=5) for _ in range(6 * 25)]
    assert all(results)  # every read, during the race, saw a complete entry or none, never a torn one
    files = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert files == [reuse.StageStore(tmp_path).path(key)]  # one entry, no temporary file left behind
    assert reuse.StageStore(tmp_path).get(key) is not None


def test_a_store_entry_must_be_keyed_by_its_own_document(tmp_path):
    with pytest.raises(ValueError):
        reuse.StageStore(tmp_path).put("0" * 64, {"x": 1}, "s", {}, {})


# ---- the two layers: per-SCF checkpoint inside one OUT, stages across runs ---------------------------------------


def test_an_interrupted_measurement_resumes_from_its_checkpoint_then_is_stored_for_the_next_run(
    tmp_path, engine, monkeypatch
):
    from smeltery.tiers import FieldInteraction

    cfg, store, out = _config(tmp_path, SMALL.format(floor=0.0)), tmp_path / "store", tmp_path / "a"
    real, calls = FieldInteraction.scf, [0]

    def dies_after_7(self, *a):
        if calls[0] >= 7:
            raise RuntimeError("killed")
        calls[0] += 1
        return real(self, *a)

    with monkeypatch.context() as m:
        m.setattr(FieldInteraction, "scf", dies_after_7)
        assert _run(cfg, out, store) == 3
    assert not _entries(store)  # a measurement that did not finish is not a stage anyone may reuse
    assert len(_legs(store)) == 7  # but each SCF it finished is a leg any run may reuse
    logged = [e["stage"] for e in reuse.read_progress(out)]
    assert "poses" in logged and "field_interaction" not in logged
    engine.reset()
    assert _run(cfg, out, store) == 0  # same OUT: the checkpoint gives back the 7 finished SCFs
    assert engine.measurement_calls() == N_SCFS - 7
    assert len(_entries(store)) == 1
    engine.reset()
    assert _run(cfg, tmp_path / "b", store) == 0  # a new OUT: the stored stage, no SCF at all
    assert engine.calls() == []


def test_an_interrupted_measurement_resubmitted_into_a_new_out_reruns_only_its_unfinished_scfs(
    tmp_path, engine, monkeypatch
):
    from smeltery.tiers import FieldInteraction

    cfg, store = _config(tmp_path, SMALL.format(floor=0.0)), tmp_path / "store"
    real, calls = FieldInteraction.scf, [0]

    def dies_after_7(self, *a):
        if calls[0] >= 7:
            raise RuntimeError("killed")
        calls[0] += 1
        return real(self, *a)

    with monkeypatch.context() as m:
        m.setattr(FieldInteraction, "scf", dies_after_7)
        assert _run(cfg, tmp_path / "killed", store) == 3
    engine.reset()
    assert _run(cfg, tmp_path / "fresh", store) == 0  # what a job resubmission does: a new run directory
    assert engine.measurement_calls() == N_SCFS - 7
    scf = _record(tmp_path / "fresh")["results"]["reuse"]["scf"]
    assert (scf["reused"], scf["computed"]) == (7, N_SCFS - 7)
    assert {leg["reused_from"]["run_dir"] for leg in scf["legs"]} == {str(tmp_path / "killed")}


def test_a_new_candidate_runs_only_its_own_scfs(tmp_path, engine):
    """An active-learning iteration is the parent plus a new batch: the parent's SCFs, and every candidate's an earlier
    run measured against the same pocket, are not run again."""
    store = tmp_path / "store"
    small = SMALL.format(floor=0.0)
    assert _run(_config(tmp_path, small), tmp_path / "a", store) == 0
    engine.reset()
    more = small.replace('butanol = "CCCCO"', 'butanol = "CCCCO"\npentanol = "CCCCCO"')
    assert _run(_config(tmp_path, more, "more.toml"), tmp_path / "b", store) == 0
    assert _stages(tmp_path / "b")["field_interaction"]["reused"] is False  # another plan: the stage is new
    assert engine.measurement_calls() == 2 * 3  # pentanol's 3 poses x (vacuum + field), nothing else
    scf = _record(tmp_path / "b")["results"]["reuse"]["scf"]
    assert (scf["reused"], scf["computed"]) == (N_SCFS, 6)
    assert {leg["candidate"] for leg in scf["legs"]} == {"ethanol", "propanol", "butanol"}
    a, b = _record(tmp_path / "a")["results"]["per_pose"], _record(tmp_path / "b")["results"]["per_pose"]
    assert {k: b[k] for k in a} == a  # the reused SCFs give the numbers they gave before


# ---- cancellation, through the local job backend ---------------------------------------------------------------


TINY = """
campaign = "tiny"
parent = "ethanol"

[candidates]
ethanol = "CCO"
propanol = "CCCO"

[poses]
n_poses = 2
relax_unmapped = true

[[pocket.site]]
q = 1.0
atom = 2
from_atom = 1
distance = 3.0

[cut]
keep = 1
z = 2.0
floor = 0.0

[recheck]
scale = 1.0
"""


def _wait(pred, timeout: float = 120.0, what: str = "condition"):
    t0 = time.monotonic()
    while True:
        got = pred()
        if got:
            return got
        if time.monotonic() - t0 > timeout:
            raise TimeoutError(f"{what} never held")
        time.sleep(0.1)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:
        return Path(f"/proc/{pid}/stat").read_text().split()[2] != "Z"
    except OSError:
        return True


def test_a_cancel_mid_run_leaves_the_completed_stages_reusable_and_the_interrupted_one_not(tmp_path, engine, capsys):
    schema = pytest.importorskip("attestation_schema")
    from smeltery import jobs

    runner = [sys.executable, str(Path(fake_ferric.__file__).resolve()), "_job"]
    backend = jobs.LocalJobBackend(tmp_path / "ws", runner=runner)
    try:
        engine.set(rules={"ethanol pose 0 recheck|field": "hang"})  # the analysis hangs, after the measurement
        h = backend.submit(jobs.campaign_spec(_config(tmp_path, TINY), tmp_path / "first"))
        pid = _wait(lambda: (engine.dir / "hanging").is_file() and int((engine.dir / "hanging").read_text()))
        assert backend.cancel(h).state is schema.JobState.CANCELLED
        _wait(lambda: not _alive(pid), timeout=30, what="the cancelled run dying")  # SIGTERM reached the run
        rec = schema.read(h.run_dir)
        assert rec.status == "cancelled"
        done = rec.ext[jobs.EXT]["stages_completed"]
        names = [e["stage"] for e in done]
        assert {"poses", "pocket", "parity", "field_interaction", "cut"} <= set(names)
        assert "recheck" not in names  # interrupted: not completed, not stored
        capsys.readouterr()
        assert main(["status", h.run_dir, "--root", str(tmp_path / "ws")]) == 0
        printed = capsys.readouterr().out
        assert printed.startswith("cancelled") and "field_interaction" in printed

        engine.set(rules={})
        engine.reset()
        h2 = backend.submit(jobs.campaign_spec(_config(tmp_path, TINY, "again.toml"), tmp_path / "second"))
        _wait(lambda: backend.status(h2).state in schema.TERMINAL, what="the resubmission finishing")
        assert backend.status(h2).state is schema.JobState.COMPLETE
        assert engine.measurement_calls() == 0  # the measurement the cancelled job finished
        assert engine.recheck_calls() == 4  # the analysis it did not: 2 candidates x 2 poses
        stages = _stages(Path(h2.run_dir))
        assert stages["field_interaction"]["reused"] is True
        assert stages["field_interaction"]["reused_from"]["run_dir"] == h.run_dir
        assert stages["recheck"]["reused"] is False
        # the complete record is the job's (its run_id) and keeps the reuse provenance in ext.smeltery.reuse
        rec2 = schema.read(h2.run_dir)
        assert rec2.run_id == h2.run_id and rec2.status == "complete"
        reused = {r["stage"]: r for r in rec2.ext["smeltery"]["reuse"]["stages"]}
        assert reused["field_interaction"]["reused_from"]["run_dir"] == h.run_dir
    finally:
        backend.queue.stop_live("test teardown")


def test_a_temporal_cancel_lists_its_completed_stages():
    pytest.skip(
        "needs a Temporal server: tests/test_temporal_campaign.py::"
        "test_a_cancel_reaches_the_running_tier_and_the_workflow_ends_cancelled checks a cancelled Temporal job's "
        "stages_completed (its workflow logs its stages like a local job); the Temporal backend neither reads nor "
        "writes the stage store"
    )


# ---- through MCP: screen_candidates and run_status ---------------------------------------------------------------


POCKET = """
schema_version = 1
[[pocket.site]]
q = 1.0
atom = 2
from_atom = 1
distance = 3.0
"""


def test_resubmitting_a_screen_reports_the_stages_it_reuses(tmp_path, engine):
    pytest.importorskip("mcp.server.mcpserver", reason="the MCP surface needs the `mcp` extra")
    pytest.importorskip("attestation_schema")
    import asyncio

    from smeltery import jobs
    from smeltery.mcp.server import ToolContext, build_server
    from smeltery.settings import resolve

    runner = [sys.executable, str(Path(fake_ferric.__file__).resolve()), "_job"]
    backend = jobs.LocalJobBackend(tmp_path / "ws", runner=runner)
    server = build_server(ToolContext(resolve({}), root=str(tmp_path / "ws"), backend=backend))

    def call(name, **kw):
        return asyncio.run(server.call_tool(name, kw)).structured_content

    target = _config(tmp_path, POCKET, "target.toml")
    ligands = {"ethanol": "CCO", "propanol": "CCCO"}

    def screen_and_finish():
        out = call("screen_candidates", target=str(target), ligand_set=ligands, keep=1)
        _wait(lambda: call("run_status", handle=out["handle"])["finished"], what="the screen finishing")
        return out, call("run_status", handle=out["handle"])

    try:
        first, done = screen_and_finish()
        assert (first["reused_stages"], first["reusable_stages"]) == (0, 1)
        assert done["state"] == "complete" and {t["state"] for t in done["tiers"]} == {"done"}
        engine.reset()
        again, done = screen_and_finish()
        assert (again["reused_stages"], again["reusable_stages"]) == (1, 1)
        assert "Reused 1 of 1 stages" in again["note"]
        assert done["state"] == "complete" and engine.calls() == []
        measured = next(t for t in done["tiers"] if t["stage"] == "field_interaction")
        assert measured["state"] == "reused" and "identical earlier run" in measured["note"]
    finally:
        backend.queue.stop_live("test teardown")


# ---- where the run came from ------------------------------------------------------------------------------


def test_a_run_records_the_pipeline_and_parent_it_was_launched_from(tmp_path, engine):
    """The flags Bench passes when it launches a pipeline reach the record as `results.lineage`, so a run can say
    where it came from. The pipeline is named by its stable id, never by a folder the user may rename."""
    cfg, store = _config(tmp_path, SMALL.format(floor=0.0)), tmp_path / "store"
    assert (
        _run(
            cfg,
            tmp_path / "a",
            store,
            "--from-pipeline",
            "pipe0123:cfgsha",
            "--from-run",
            "parentdigest:parentstamp",
        )
        == 0
    )
    rec = _record(tmp_path / "a")
    assert rec["results"]["lineage"] == {
        "template": {"id": "pipe0123", "config_sha256": "cfgsha"},
        "parent_run": {"input_digest": "parentdigest", "record_sha256": "parentstamp"},
    }


def test_a_run_launched_by_hand_records_no_lineage_and_hashes_the_same(tmp_path, engine):
    """A run started from the command line came from no pipeline, so the key is absent rather than empty. And the
    input digest does not move: lineage says where a run came from, never what it computed, so the same config
    forked and unforked is the same run to every digest that matters."""
    cfg, store = _config(tmp_path, SMALL.format(floor=0.0)), tmp_path / "store"
    assert _run(cfg, tmp_path / "plain", store) == 0
    plain = _record(tmp_path / "plain")
    assert "lineage" not in plain["results"]

    assert _run(cfg, tmp_path / "forked", store, "--from-pipeline", "pipe0123:cfgsha") == 0
    forked = _record(tmp_path / "forked")
    assert forked["results"]["lineage"] == {"template": {"id": "pipe0123", "config_sha256": "cfgsha"}}
    assert forked["input_digest"] == plain["input_digest"], "lineage is not an input"
