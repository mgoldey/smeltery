"""Prebuilt pipelines over HTTP: the list, and starting a workspace pipeline from one."""

import hashlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from bench.fakes import FakeIdentity, FakeTaskQueue, FixedClock
from smeltery.bench.adapters.prebuilt_source import NOT_INPUTS
from smeltery.bench.adapters.run_store import FilesystemRunStore
from smeltery.bench.app import Settings, create_app

#: Every example the landing page offers. Two packages ship them: the prebuilts, and the workflow examples,
#: which ask a question about a method rather than ranking candidates. The CLI has always resolved a name
#: against both (`pipeline_new`), so a list of one package's names was a list of what the page was missing.
NAMES = [
    "alkane-benchmark",
    "azo-dyes",
    "benzoic-2tier",
    "benzoic-funnel",
    "benzoic-pbe",
    "benzoic-rhf",
    "conformer-ladder",
    "danuglipron-halogen",
    "docking",
    "proton-relay",
    "structure",
]
SRC = Path(__file__).resolve().parents[2] / "src" / "smeltery"
PREBUILT = SRC / "prebuilt"
WORKFLOW_EXAMPLES = SRC / "workflows" / "examples"


def shipped(name: str) -> Path:
    """The folder `name` ships in, whichever package that is."""
    return next(r / name for r in (PREBUILT, WORKFLOW_EXAMPLES) if (r / name / "pipeline.toml").is_file())


def _tree(folder: Path, skip: tuple[str, ...] = ()) -> dict[str, str]:
    return {
        str(p.relative_to(folder)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(folder.rglob("*"))
        if p.is_file() and not set(p.relative_to(folder).parts) & set(skip)
    }


def _real_client(tmp_path):
    root = tmp_path / "bench-root"
    app = create_app(
        run_store=FilesystemRunStore(root),
        task_queue=FakeTaskQueue(),
        identity=FakeIdentity("mg"),
        clock=FixedClock(),
        settings=Settings(root=root, studies=(), web_dir=tmp_path / "no-web"),
    )
    return TestClient(app), root


def test_the_route_lists_every_prebuilt_with_their_three_lines_and_the_example_verdict(client_for):
    c, _ = client_for()
    got = c.get("/api/prebuilt")
    assert got.status_code == 200, got.text
    by = {p["name"]: p for p in got.json()}
    assert sorted(by) == NAMES
    for n in NAMES:
        # The card shows three lines; an about.md may carry more (how to point the example at your own data, a
        # citation), which stays in the file. The attribution a copy has to keep rides on the copied input file
        # itself, not on about.md, which a copy does not take.
        lines = (shipped(n) / "about.md").read_text().strip().splitlines()
        assert [by[n]["about"], by[n]["needs"], by[n]["teaches"]] == lines[:3]
    assert {n: (by[n]["verdict"] or {}).get("state") for n in NAMES} == {
        "azo-dyes": "UNRANKED",  # its own calibration measures a 49 nm floor, so six dyes tie across keep=5
        "benzoic-2tier": "RESOLVED",
        "benzoic-funnel": "UNRANKED",  # three docked poses cannot separate two para halogens
        "benzoic-pbe": "RESOLVED",
        "benzoic-rhf": "RESOLVED",
        "danuglipron-halogen": "RESOLVED",  # the 2026-12-25 re-measure: 4 groups, so keep=3 has 3 to keep
        "docking": "UNRANKED",
        # No verdict at all. These do ship an example run, but it answers a question about a method rather than
        # ranking candidates, so every result key a verdict is made of is absent by design and reporting that as
        # INCOMPLETE would read as a broken ranking. They carry `answer` instead, asserted below.
        "alkane-benchmark": None,
        "conformer-ladder": None,
        "proton-relay": None,
        "structure": "UNRANKED",
    }
    assert "pdb2pqr30" in by["docking"]["needs"]
    # Of the two kinds, exactly one carries an answer and exactly one carries a verdict, and never both: an
    # example that ranks candidates says what it resolved in its verdict, and the rest say it in a sentence.
    method_questions = ["alkane-benchmark", "conformer-ladder", "proton-relay"]
    assert [n for n in NAMES if by[n]["answer"]] == method_questions
    for n in method_questions:
        assert by[n]["verdict"] is None, n
        assert by[n]["answer"].strip()


def test_a_method_questions_answer_is_the_sentence_its_shipped_run_wrote(client_for):
    """The answer comes off the record rather than out of about.md, so the card cannot claim an answer the run
    did not reach. That is the whole reason to ship the run: the two could otherwise drift apart silently."""
    from smeltery.bench.adapters.prebuilt_source import PackagedPrebuilts

    source = PackagedPrebuilts()
    c, _ = client_for()
    by = {p["name"]: p for p in c.get("/api/prebuilt").json()}
    for n in ("alkane-benchmark", "conformer-ladder", "proton-relay"):
        record = source.example_record(n)
        assert record is not None, f"{n} ships no run record"
        assert by[n]["answer"] == record["results"]["answer"]


def test_the_route_returns_the_curated_order_not_the_alphabet(client_for):
    """`names()` sorts, which puts benzoic-pbe above benzoic-rhf; the landing page's first card must be the
    teaching example, so the route returns the order each prebuilt's gallery.toml declares."""
    from smeltery.bench.adapters.prebuilt_source import ordered_names

    c, _ = client_for()
    order = ordered_names()
    assert [p["name"] for p in c.get("/api/prebuilt").json()] == order
    assert order[0] == "benzoic-rhf"
    assert sorted(order) == NAMES  # alphabetical would have been a different list


def test_every_prebuilt_is_ranked_and_tiered_deliberately():
    """A new prebuilt must be given a place, not appear silently at the end of the list."""
    from smeltery.bench.adapters.prebuilt_source import names, ordered_names, places

    assert set(ordered_names()) == set(names()) == set(places())


def test_where_a_prebuilt_sits_is_declared_beside_it_not_listed_in_library_code():
    """Library code must not name a campaign target (tests/test_migration_rules.py, issue #8). A tuple of every
    shipped example here would have to, so each example declares its own rank and tier in its own folder."""
    from smeltery.bench.adapters import prebuilt_source
    from smeltery.bench.api import prebuilt

    for P in (prebuilt, prebuilt_source):
        source = Path(P.__file__).read_text()
        for token in ("danuglipron", "7LCJ", "GLP1R"):
            assert token not in source, f"{token!r} is back in library code"
    for n in NAMES:  # ...and every shipped example really does carry its placement
        assert (shipped(n) / "gallery.toml").is_file(), n


def test_each_tier_has_one_card_and_each_variant_names_its_parent(client_for):
    c, _ = client_for()
    got = {p["name"]: p for p in c.get("/api/prebuilt").json()}
    cards = [p for p in got.values() if p["tier"] != "variant"]
    # A tier holds one card except `method_question`, which holds three: a benchmark, a conformer ladder and a
    # reaction path ask three different questions, so folding two of them under the third as variants would
    # tell the reader they are versions of one example when they share nothing but their kind.
    assert [p["name"] for p in cards] == [
        "benzoic-rhf",
        "docking",
        "danuglipron-halogen",
        "alkane-benchmark",
        "conformer-ladder",
        "proton-relay",
    ]
    assert [p["tier"] for p in cards] == [
        "start_here",
        "teaches_unranked",
        "real_campaign",
        "method_question",
        "method_question",
        "method_question",
    ]
    variants = {n: p["variant_of"] for n, p in got.items() if p["tier"] == "variant"}
    assert variants == {
        "benzoic-pbe": "benzoic-rhf",
        "benzoic-2tier": "benzoic-rhf",
        "benzoic-funnel": "docking",
        "structure": "docking",
        "azo-dyes": "danuglipron-halogen",
    }
    assert all(p["variant_of"] is None for p in cards)
    assert set(variants.values()) <= set(got)  # a variant never points at a prebuilt that is not shipped


def test_the_third_line_states_the_example_runs_outcome(client_for):
    """`teaches` is what makes an UNRANKED example read as a lesson, so it has to agree with the verdict."""
    c, _ = client_for()
    for p in c.get("/api/prebuilt").json():
        teaches = p["teaches"].lower()
        assert teaches, p["name"]
        if p["verdict"] is None:  # a method question ranks nothing, so its third line is the answer instead
            continue
        want = "resolves" if p["verdict"]["state"] == "RESOLVED" else "does not resolve"
        assert teaches.startswith(want), (p["name"], p["teaches"])


def test_starting_from_a_prebuilt_copies_it_and_leaves_it_alone(tmp_path):
    c, root = _real_client(tmp_path)
    before = _tree(PREBUILT)
    for n in NAMES:
        r = c.post("/api/pipelines", json={"name": f"my-{n}", "from_prebuilt": n})
        assert r.status_code == 201, r.text
        doc = r.json()
        # R15: the text is the packaged pipeline.toml exactly, with no workspace defaults copied in
        assert doc["toml"].encode() == (shipped(n) / "pipeline.toml").read_bytes()
        folder = Path(doc["folder"])
        assert (folder / "config.toml").read_bytes() == (shipped(n) / "pipeline.toml").read_bytes()
        # Every input the config reads is copied; the example's own metadata (the blurb, where it sits in the
        # gallery) and its runs are not, because they describe the shipped example rather than the user's copy.
        for f in shipped(n).iterdir():
            if f.name not in NOT_INPUTS:
                assert (folder / f.name).read_bytes() == f.read_bytes()
            elif f.is_file():
                assert not (folder / f.name).exists(), f"{n}: {f.name} describes the example, not the copy"
        if (PREBUILT / n / "run").exists():  # the example run, without a --temporal run's scratch or live marker
            assert _tree(PREBUILT / n / "run", skip=("temporal", "running.json")) == _tree(folder / "run")
        assert not (folder / "imported").exists()
        # edit the copy: save over it, then change its run directory
        put = c.put(f"/api/pipelines/my-{n}", json={"toml": doc["toml"] + "# edited\n", "base_sha256": doc["sha256"]})
        assert put.status_code == 200, put.text
        for p in (folder / "run").glob("run-*.json"):
            p.write_text("{}")
    assert _tree(PREBUILT) == before


def test_the_example_run_is_listed_as_a_run_under_the_new_pipeline(tmp_path):
    c, root = _real_client(tmp_path)
    assert c.get("/api/runs").json() == []
    doc = c.post("/api/pipelines", json={"name": "pbe", "from_prebuilt": "benzoic-pbe"}).json()
    runs = c.get("/api/runs").json()
    assert len(runs) == 1
    assert runs[0]["path"].startswith(str(Path(doc["folder"]) / "run"))
    assert runs[0]["verdict"]["state"] == "RESOLVED"
    # the copied pipeline is complete: no step wants input, and none is stale or changed
    steps = c.post("/api/pipelines/steps", json={"toml": doc["toml"]}).json()["steps"]
    assert {s["state"] for s in steps} <= {"ready", "off"} and "ready" in {s["state"] for s in steps}


def test_an_unknown_prebuilt_or_a_taken_name_is_refused(tmp_path):
    c, _ = _real_client(tmp_path)
    r = c.post("/api/pipelines", json={"name": "x", "from_prebuilt": "nope"})
    assert r.status_code == 400 and "unknown prebuilt" in r.json()["reason"]
    assert c.post("/api/pipelines", json={"name": "x", "from_prebuilt": "docking"}).status_code == 201
    assert c.post("/api/pipelines", json={"name": "x", "from_prebuilt": "docking"}).status_code == 409


def test_copy_plan_leaves_the_imported_record_behind():
    from smeltery.bench.adapters.prebuilt_source import copy_plan

    plan = copy_plan("danuglipron-halogen")
    assert not [r for r in plan if r.split("/")[0] == "imported"]
    assert {"7LCJ_pocket.pdb", "conf_00_cryo_em.xyz"} <= set(plan)


def test_copy_plan_leaves_a_temporal_runs_scratch_and_live_marker_behind():
    """A --temporal run keeps OUT/temporal/ (its poses and fields) and OUT/temporal/running.json (the workflow it
    belongs to) while it runs: a copy holds the example run's record and log, never those."""
    from smeltery.bench.adapters.prebuilt_source import _copied, copy_plan

    assert _copied("run/calcs.jsonl") and _copied("run/run-abc.json") and _copied("run/inputs/x/y.pdb")
    assert not _copied("run/temporal/work.json") and not _copied("run/temporal/running.json")
    assert not _copied("run/running.json") and not _copied("imported/run-x.json") and not _copied("about.md")
    for n in NAMES:
        assert not [r for r in copy_plan(n) if "temporal" in r.split("/")[1:] or r.endswith("running.json")]


def test_the_guard_refuses_a_prebuilt_nobody_ranked(monkeypatch):
    """A sixth folder in the wheel is a deliberate decision about the landing page, not a silent sixth row."""
    from smeltery.bench.adapters import prebuilt_source as P

    monkeypatch.setattr(P, "names", lambda: [*NAMES, "sixth"])
    with pytest.raises(RuntimeError, match="ships no gallery.toml"):
        P.ordered_names()


def test_the_guard_refuses_a_variant_pointing_at_a_variant(monkeypatch):
    from smeltery.bench.adapters import prebuilt_source as P

    real = P._place
    monkeypatch.setattr(
        P,
        "_place",
        lambda n: P.Place(rank=4, tier="variant", variant_of="benzoic-pbe") if n == "structure" else real(n),
    )
    with pytest.raises(RuntimeError, match="not a card of its own"):
        P.ordered_names()


def test_the_guard_refuses_two_prebuilts_claiming_one_rank(monkeypatch):
    """Two examples at the same rank would order themselves by whatever sorted() happened to do."""
    from smeltery.bench.adapters import prebuilt_source as P

    real = P._place
    monkeypatch.setattr(
        P,
        "_place",
        lambda n: P.Place(rank=1, tier="variant", variant_of="benzoic-rhf") if n == "benzoic-pbe" else real(n),
    )
    with pytest.raises(RuntimeError, match="both claim rank 1"):
        P.ordered_names()


def test_the_guard_refuses_a_placement_that_is_not_a_tier(monkeypatch, tmp_path):
    """gallery.toml is data in the wheel, so a typo in it must be reported, not silently accepted."""
    from smeltery.bench.adapters import prebuilt_source as P

    bad = tmp_path / "benzoic-rhf"
    bad.mkdir()
    (bad / "gallery.toml").write_text('rank = 1\ntier = "startt_here"\n')
    monkeypatch.setattr(P, "root", lambda name=None: tmp_path)
    with pytest.raises(RuntimeError, match="tier must be one of"):
        P._place("benzoic-rhf")
