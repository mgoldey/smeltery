"""`smeltery.workflows`: levels of theory, the calculator they run through, and the benchmark workflow.

The engine is the real ferric on molecules small enough to take milliseconds, except where a failure has to be made to
happen. `tests/test_mcp_workflows.py` drives the same workflows as an agent does.
"""

from __future__ import annotations

import json
import math
import statistics
import tomllib
from pathlib import Path

import numpy as np
import pytest

from smeltery import workflows
from smeltery.cli import main
from smeltery.config import ConfigError, validate_config
from smeltery.model import HARTREE_TO_KCAL
from smeltery.tiers import xtb_energy_gradient, xtb_path
from smeltery.workflows import benchmark_set, levels, reaction, refine, scan
from smeltery.workflows.levels import CalculationError, Calculator, Geometry, Level, parse_xyz

EXAMPLES = Path(workflows.__file__).parent / "examples"
ACONF = EXAMPLES / "alkane-benchmark" / "aconf.toml"
REFERENCES = {0.6: 60.0, 0.9: 14.0, 1.1: 42.0, 1.4: 85.0}


def h2(r: float) -> Geometry:
    return Geometry.of(("H", "H"), [[0, 0, 0], [0, 0, r]])


def h2_set(references: dict[float, float] = REFERENCES, *, unit: str = "kcal/mol", extra: str = "") -> str:
    """Stretching H2 from 0.74 A: a set whose every calculation takes milliseconds. The references are invented."""
    out = (
        f'schema = "smeltery.reference-set/1"\nname = "h2"\ntitle = "H2 stretched"\nunit = "{unit}"\nsource = "none"\n'
    )
    for r in (0.74, *references):
        out += f"\n[[structure]]\nname = \"r{r}\"\nxyz = '''\n{h2(r).xyz()}'''\n"
    for r, ref in references.items():
        out += f'\n[[entry]]\nname = "to-{r}"\nreference = {ref}\nstoichiometry = {{ "r0.74" = -1, "r{r}" = 1 }}\n'
    return out + extra


def write_config(d: Path, levels_: list[str], text: str | None = None) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    (d / "set.toml").write_text(h2_set() if text is None else text)
    cfg = d / "pipeline.toml"
    cfg.write_text(f'campaign = "h2"\n[benchmark]\nset = "set.toml"\nlevels = {json.dumps(levels_)}\n')
    return cfg


def record_in(out: Path) -> dict:
    [path] = out.glob("run-*.json")
    return json.loads(path.read_text())


# ---- levels ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "label", "engines"),
    [
        ("HF/STO-3G", "HF/sto-3g", ("ferric",)),
        ("pbe-d3bj/def2-SVP", "PBE-D3BJ/def2-svp", ("ferric",)),
        ("cam-b3lyp/6-31g*", "CAM-B3LYP/6-31g*", ("ferric",)),
        ("cam-b3lyp-mbd/def2-svp", "CAM-B3LYP-MBD/def2-svp", ("ferric",)),
        ("mp2/cc-pVDZ", "RI-MP2/cc-pvdz", ("ferric",)),
        ("gfn2", "GFN2-xTB", ("xtb",)),
        ("mmff94", "MMFF94", ("rdkit",)),
    ],
)
def test_a_level_reads_as_a_chemist_writes_it_and_back(text, label, engines):
    level = Level.parse(text)
    assert (level.label, level.engines) == (label, engines)
    assert Level.parse(level.label) == level
    assert workflows.levels.re.fullmatch(r"[a-z0-9][a-z0-9._-]*", level.slug)  # a core-record step name


@pytest.mark.parametrize("text", ["", "pbe", "/def2-svp", "pbe/", 3, None])
def test_a_level_that_names_no_method_and_basis_is_refused(text):
    with pytest.raises(ConfigError, match="level"):
        Level.parse(text)


@pytest.mark.needs_ferric
@pytest.mark.parametrize(
    ("text", "why"),
    [("hf/no-such-basis", "unknown bundled basis"), ("nonsense/sto-3g", "nonsense"), ("rimp2/sto-3g", "sto-3g-rifit")],
)
def test_a_level_this_ferric_cannot_run_is_refused_before_any_work(text, why):
    with pytest.raises(ConfigError, match=why):
        Level.parse(text).check()


def test_xyz_reads_every_frame_and_names_the_line_it_cannot():
    two = h2(0.7).xyz("a") + "\n" + h2(0.8).xyz("b")
    assert [g.coords[1][2] for g in parse_xyz(two)] == [0.7, 0.8]
    for bad in ("", "2\n\nH 0 0 0\n", "1\n\nQq 0 0 0\n", "1\n\nH 0 0 x\n", "1\n\nH 0 0 nan\n"):
        with pytest.raises(ConfigError):
            parse_xyz(bad, where="given")


# ---- calculations ----------------------------------------------------------------------------------------------


@pytest.mark.needs_ferric
def test_a_dispersion_corrected_energy_is_ferrics_own_and_shares_its_scf():
    """PBE-D3BJ is built from PBE's SCF plus the pair term. It has to equal the energy ferric gives for both at once."""
    import ferric

    water = Geometry.of(("O", "H", "H"), [[0, 0, 0], [0, 0, 0.96], [0.93, 0, -0.24]])
    calc = Calculator()
    plain = calc.energy(Level.parse("pbe/sto-3g"), water, "w")
    both = calc.energy(Level.parse("pbe-d3bj/sto-3g"), water, "w")
    assert len(calc.log) == 1  # one SCF for the two
    mol, bs = ferric.Molecule.from_xyz_string(water.xyz()), ferric.BasisSet.bundled("sto-3g")
    whole = ferric.run_dft(mol, bs, "pbe", dispersion="d3bj", grid_prune=levels.GRID, **levels.SCF)
    assert both == pytest.approx(whole.energy, abs=1e-9)
    assert both - plain == pytest.approx(whole.e_dispersion, abs=1e-12) and both < plain


@pytest.mark.needs_ferric
def test_the_integration_grid_puts_butanes_conformers_in_the_right_order():
    """ferric 0.1.0rc15's default grid has gauche butane BELOW trans at PBE; the grid pinned here does not (`GRID`).
    PBE without dispersion overestimates the 0.60 kcal/mol reference, and a sign flip is what a coarse grid does."""
    s = benchmark_set.load_set(ACONF).structures
    calc = Calculator()
    level = Level.parse("pbe/def2-svp")
    gap = (calc.energy(level, s["B_G"], "g") - calc.energy(level, s["B_T"], "t")) * HARTREE_TO_KCAL
    assert 0.65 < gap < 0.85


def test_a_failed_calculation_is_logged_once_and_never_retried(monkeypatch):
    calls = []

    def fail(level, geom, label):
        calls.append(label)
        raise CalculationError(f"{label}: no")

    monkeypatch.setattr(levels, "_energy", fail)
    calc = Calculator()
    for _ in range(2):
        with pytest.raises(CalculationError, match="x: no"):
            calc.energy(Level.parse("hf/sto-3g"), h2(0.7), "x")
    assert calls == ["x"] and [r["ok"] for r in calc.log] == [False]


# ---- the reference set -----------------------------------------------------------------------------------------


def test_the_shipped_set_is_the_published_one():
    r = benchmark_set.load_set(ACONF)
    assert (len(r.structures), len(r.entries), r.unit) == (18, 15, "kcal/mol")
    assert {e.name: e.reference for e in r.entries}["H_x+g-x+"] == 4.925
    assert r.shared == 14  # every entry but butane's shares its all-trans chain with another


def test_the_shipped_set_carries_its_credit_and_licence_wherever_it_is_copied(tmp_path):
    """CC BY 4.0 asks for the credit, the licence and what was changed; `smeltery new` hands the file on."""
    from smeltery.pipeline_new import main as new

    assert new([str(tmp_path / "mine"), "--from", "alkane-benchmark"]) == 0
    text = (tmp_path / "mine" / "aconf.toml").read_text()
    for owed in ("(c) 2017 Lars Goerigk", "https://creativecommons.org/licenses/by/4.0/", "Changed here", "C7CP04913G"):
        assert owed in text
    assert "CC BY 4.0" in benchmark_set.load_set(ACONF).source


@pytest.mark.parametrize(
    ("text", "why"),
    [
        (h2_set().replace('source = "none"', ""), "source"),
        (h2_set().replace("reference-set/1", "reference-set/9"), "schema"),
        (h2_set(unit="furlong"), "furlong"),
        (h2_set().replace('"r0.6" = 1', '"r0.6" = 2'), "does not balance in H"),
        (h2_set().replace('"r0.6" = 1', '"nowhere" = 1'), "nowhere"),
        (h2_set().replace("reference = 60.0", "reference = nan"), "no reference value"),
        (h2_set(extra="\n[[structure]]\nname='spare'\nxyz='''\n1\n\nHe 0 0 0\n'''\n"), "spare"),
        (h2_set(extra="\n[[structure]]\nname='odd'\nxyz='''\n1\n\nH 0 0 0\n'''\n"), "1 electrons"),
        (h2_set({}), "no \\[\\[entry\\]\\]"),
    ],
)
def test_an_incomplete_reference_set_is_refused(tmp_path, text, why):
    p = tmp_path / "set.toml"
    p.write_text(text)
    with pytest.raises(ConfigError, match=why):
        benchmark_set.load_set(p)


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"benchmark": {"set": "s"}}, "levels"),
        ({"benchmark": {"set": "s", "levels": []}}, "levels"),
        ({"benchmark": {"set": "s", "levels": ["hf/sto-3g", "HF/STO-3G"]}}, "twice"),
        ({"benchmark": {"set": "s", "levels": ["mmff94"]}}, "bonds"),
        ({"benchmark": {"set": "s", "levels": ["hf/sto-3g"], "floor": 1}}, "floor"),
        ({"pocket": {}}, "pocket"),
        ({"campaign": ""}, "campaign"),
    ],
)
def test_a_config_that_is_not_a_benchmark_is_refused(change, why):
    cfg = {"campaign": "c", "benchmark": {"set": "s", "levels": ["hf/sto-3g"]}, **change}
    with pytest.raises(ConfigError, match=why):
        validate_config(cfg)


# ---- statistics ------------------------------------------------------------------------------------------------


def rows(a: list[float | None], b: list[float | None]) -> list[dict]:
    return [{"name": f"e{i}", "errors": {"A": x, "B": y}} for i, (x, y) in enumerate(zip(a, b, strict=True))]


def test_the_statistics_are_over_the_entries_that_finished_and_say_so():
    s = benchmark_set.statistics_of("A", rows([1.0, -3.0, None], [0, 0, 0]))
    assert (s["n"], s["of"], s["worst"]) == (2, 3, "e1")
    assert (s["mae"], s["mean_error"], s["max_abs_error"]) == (2.0, -1.0, 3.0)
    assert s["rmsd"] == pytest.approx(math.sqrt(5.0))
    assert benchmark_set.statistics_of("A", rows([None], [0]))["mae"] is None


def test_two_levels_are_told_apart_only_past_two_standard_errors():
    r = rows([1.0, 1.1, 0.9, 1.0], [0.1, -0.1, 0.1, 0.0])
    c = benchmark_set.compare("A", "B", r)
    d = [abs(x["errors"]["A"]) - abs(x["errors"]["B"]) for x in r]
    assert c["difference"] == pytest.approx(statistics.fmean(d))
    assert c["sem"] == pytest.approx(statistics.stdev(d) / 2)
    assert c["better"] == "B"
    # the same mean difference with a spread that swallows it: no winner
    assert benchmark_set.compare("A", "B", rows([3.0, 0.1, 0.2, 0.3], [0.1, 1.0, 0.2, 0.1]))["better"] is None
    assert benchmark_set.compare("A", "B", rows([1.0, 2.0], [0.0, 0.0]))["difference"] is None  # two are no spread


# ---- the run ---------------------------------------------------------------------------------------------------


@pytest.mark.needs_ferric
def test_a_benchmark_runs_records_itself_and_reuses_every_calculation(tmp_path, capsys):
    cfg = write_config(tmp_path / "p", ["hf/sto-3g", "hf/6-31g"])
    store = ["--stage-cache", str(tmp_path / "stages")]
    assert main(["run", str(cfg), "--out", str(tmp_path / "a"), *store]) == 0
    out = capsys.readouterr().out
    assert "HF/6-31g" in out and "is off by" in out
    rec = record_in(tmp_path / "a")
    b = rec["results"]["benchmark"]
    assert rec["results"]["calculations"] == {"total": 10, "reused": 0, "failed": 0, "file": "calcs.jsonl"}

    # the numbers are the ones ferric gives, put together by hand
    import ferric

    def hf(r: float) -> float:
        mol = ferric.Molecule.from_xyz_string(h2(r).xyz())
        return ferric.run_rhf(mol, ferric.BasisSet.bundled("sto-3g"), **levels.SCF).energy

    byhand = [(hf(r) - hf(0.74)) * HARTREE_TO_KCAL - ref for r, ref in REFERENCES.items()]
    assert [e["errors"]["HF/sto-3g"] for e in b["entries"]] == pytest.approx(byhand, abs=1e-6)
    assert b["levels"][0]["mae"] == pytest.approx(np.mean(np.abs(byhand)), abs=1e-6)

    assert rec["blocks"] == [{"stage": "energy", "task": "single_point", "engines": ["ferric"]}] * 2
    assert not (tmp_path / "a" / workflows.PROGRESS).exists()
    assert len((tmp_path / "a" / "calcs.jsonl").read_text().splitlines()) == 10

    # an identical run computes nothing, and one that adds a level computes only that level
    assert main(["run", str(cfg), "--out", str(tmp_path / "b"), *store]) == 0
    again = record_in(tmp_path / "b")
    assert again["results"]["calculations"]["reused"] == 10
    assert again["input_digest"] == rec["input_digest"]
    assert again["results"]["benchmark"] == b
    more = write_config(tmp_path / "q", ["hf/sto-3g", "hf/6-31g*"])
    assert main(["run", str(more), "--out", str(tmp_path / "c"), *store]) == 0
    assert record_in(tmp_path / "c")["results"]["calculations"]["reused"] == 5


@pytest.mark.needs_ferric
def test_a_run_reruns_from_its_own_directory_alone(tmp_path):
    cfg = write_config(tmp_path / "p", ["hf/sto-3g"])
    assert main(["run", str(cfg), "--out", str(tmp_path / "a")]) == 0
    (tmp_path / "p" / "set.toml").unlink()
    assert main(["run", str(tmp_path / "a" / "config.toml"), "--out", str(tmp_path / "b")]) == 0
    assert record_in(tmp_path / "a")["input_digest"] == record_in(tmp_path / "b")["input_digest"]


@pytest.mark.needs_ferric
def test_the_core_record_carries_the_errors_as_metrics_to_minimise(tmp_path):
    pytest.importorskip("attestation_schema")
    cfg = write_config(tmp_path / "p", ["hf/sto-3g"])
    assert main(["run", str(cfg), "--out", str(tmp_path / "a")]) == 0
    core = json.loads((tmp_path / "a" / "attestation" / "run.json").read_text())
    [mae] = [m for m in core["metrics"] if m["name"] == "benchmark.mae"]
    assert mae["value"] == record_in(tmp_path / "a")["results"]["benchmark"]["levels"][0]["mae"]
    assert (mae["direction"], mae["unit"], mae["labels"]) == ("min", "kcal/mol", {"level": "HF/sto-3g"})
    assert core["config"]["benchmark"]["levels"] == ["hf/sto-3g"]


@pytest.mark.needs_ferric
def test_a_failed_structure_costs_its_entries_and_is_named(tmp_path, monkeypatch, capsys):
    real = levels._energy

    def one_fails(level, geom, label):
        if label == "r0.9":
            raise CalculationError(f"{label}: the SCF did not converge in 200 iterations")
        return real(level, geom, label)

    monkeypatch.setattr(levels, "_energy", one_fails)
    cfg = write_config(tmp_path / "p", ["hf/sto-3g"])
    assert main(["run", str(cfg), "--out", str(tmp_path / "a")]) == 0
    out = capsys.readouterr().out
    assert "over 3 of 4 entries" in out and "failed: r0.9 at HF/sto-3g" in out
    b = record_in(tmp_path / "a")["results"]["benchmark"]
    assert [e["name"] for e in b["entries"] if e["errors"]["HF/sto-3g"] is None] == ["to-0.9"]

    monkeypatch.setattr(levels, "_energy", lambda *a: (_ for _ in ()).throw(CalculationError("dead")))
    assert main(["run", str(cfg), "--out", str(tmp_path / "b")]) == 3  # nothing finished: no record of a success
    assert not list((tmp_path / "b").glob("run-*.json"))
    assert (tmp_path / "b" / "calcs.jsonl").read_text().count('"ok": false') == 5


def test_a_plan_computes_nothing_and_a_workflow_runs_whole(tmp_path, capsys, monkeypatch):
    cfg = write_config(tmp_path / "p", ["hf/sto-3g"])
    monkeypatch.setattr(levels, "_ferric_refusal", lambda level: None)
    monkeypatch.setattr(levels, "_energy", lambda *a: pytest.fail("a plan computed something"))
    assert main(["run", str(cfg), "--plan"]) == 0
    assert "calculations: 5" in capsys.readouterr().out
    assert main(["run", str(cfg), "--only-candidate", "x"]) == 2


# ---- around the run --------------------------------------------------------------------------------------------


@pytest.mark.needs_ferric
def test_bench_does_not_list_a_finished_benchmark_as_a_dead_screen(tmp_path, capsys):
    from smeltery.bench.adapters.run_store import FilesystemRunStore

    cfg = write_config(tmp_path / "p", ["hf/sto-3g"])
    assert main(["run", str(cfg), "--out", str(tmp_path / "runs" / "a")]) == 0
    assert FilesystemRunStore(tmp_path / "runs").list_runs() == []
    capsys.readouterr()
    assert main(["inspect", str(tmp_path / "runs" / "a")]) == 0
    assert "is off by" in capsys.readouterr().out


@pytest.mark.parametrize("name", sorted(p.name for p in EXAMPLES.iterdir() if p.is_dir()))
def test_every_example_says_what_it_is_and_starts_a_pipeline_that_checks(name, tmp_path, capsys):
    from smeltery.pipeline_new import main as new

    about = (EXAMPLES / name / "about.md").read_text()
    assert len(about.splitlines()[0]) > 40 and "measured 20" in about
    cfg = tomllib.loads((EXAMPLES / name / "pipeline.toml").read_text())
    assert cfg["campaign"] == name and workflows.kind_of(cfg)
    assert new([str(tmp_path / "mine"), "--from", name]) == 0
    assert main(["run", str(tmp_path / "mine" / "pipeline.toml"), "--plan"]) == 0
    assert new(["--list"]) == 0
    assert name in capsys.readouterr().out


# ---- the ladder of methods -------------------------------------------------------------------------------------

WATER = Geometry.of(("O", "H", "H"), [[0, 0, 0], [0, 0, 0.96], [0.93, 0, -0.24]])


def ladder(d: Path, body: str, molecules: str = '[molecules]\nwater = "O"\n') -> Path:
    d.mkdir(parents=True, exist_ok=True)
    (d / "pipeline.toml").write_text(f'campaign = "ladder"\n{molecules}[refine]\n{body}\n')
    return d / "pipeline.toml"


def conformer(name: str, r: float, kcal: float, **heights: float) -> refine.Conformer:
    """A diatomic 'conformer' `r` apart, `kcal` up."""
    return refine.Conformer(name, h2(r), kcal / HARTREE_TO_KCAL, dict(heights))


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"molecules": None}, "either"),
        ({"refine": {"levels": ["gfn2"], "start": "s.xyz"}}, "either"),
        ({"refine": {"levels": ["hf/sto-3g", "mmff94"]}}, "only the first"),
        ({"molecules": None, "refine": {"levels": ["mmff94"], "start": "s.xyz"}}, "no bonds"),
        ({"molecules": None, "refine": {"levels": ["gfn2"], "start": "s.xyz", "conformers": 3}}, "conformers"),
        ({"refine": {"levels": ["mmff94", "gfn2"], "window": [1.0, 2.0]}}, "pass geometries on 1 times"),
        ({"refine": {"levels": ["mmff94", "gfn2"], "window": 0}}, "above 0"),
        ({"refine": {"levels": ["mmff94"], "keep": 0}}, "keep"),
        ({"refine": {"levels": ["mmff94"], "charge": 1}}, "its own charge"),
        ({"molecules": {"w": "not smiles"}}, "unparseable"),
        ({"molecules": {"w": "[CH3]"}}, "open-shell"),
        ({"molecules": {"w": "O.O"}}, "more than one molecule"),
        ({"molecules": {}}, "empty"),
    ],
)
def test_a_ladder_that_cannot_be_climbed_is_refused(change, why):
    cfg = {"campaign": "c", "molecules": {"w": "O"}, "refine": {"levels": ["mmff94"]}, **change}
    with pytest.raises(ConfigError, match=why):
        validate_config({k: v for k, v in cfg.items() if v is not None})


def test_the_cut_drops_what_is_past_the_window_then_past_the_best_and_says_why():
    dropped: list[dict] = []
    pool = [conformer("a", 1.0, 0.0), conformer("b", 1.5, 2.0), conformer("c", 2.0, 4.0), conformer("d", 2.5, 9.0)]
    kept = refine._select(pool[::-1], "L", 5.0, 2, dropped)
    assert [c.name for c in kept] == ["a", "b"]
    assert {d["conformer"]: d["why"] for d in dropped} == {
        "c": "past the best 2",
        "d": "9.0 kcal/mol up, past the 5 window",
    }
    assert kept[1].heights["L"] == pytest.approx(2.0)
    assert [c.name for c in refine._select(pool, "L", None, None, [])] == ["a", "b", "c", "d"]  # the last level


def test_a_conformer_found_twice_is_one_that_stood_as_high_as_the_better_find():
    """Two starts that fall into one minimum: keeping only the lower one's history would say the cheap level had
    misjudged a conformer it ranked first."""
    dropped: list[dict] = []
    [one] = refine._select(
        [conformer("a", 1.0, 0.0, cheap=3.0), conformer("b", 1.1, 0.05, cheap=0.0)], "L", 5, None, dropped
    )
    assert one.name == "a" and one.heights["cheap"] == 0.0
    assert dropped == [{"conformer": "b", "why": "the same conformer as a"}]
    # as close in energy but not in shape, or in shape but not in energy: two conformers
    assert len(refine._select([conformer("a", 1.0, 0.0), conformer("b", 1.5, 0.05)], "L", 5, None, [])) == 2
    assert len(refine._select([conformer("a", 1.0, 0.0), conformer("b", 1.1, 0.5)], "L", 5, None, [])) == 2


def test_a_shape_does_not_depend_on_numbering_placement_or_handedness():
    rng = np.random.default_rng(1)
    symbols, x = ("C", "H", "H", "F", "O"), rng.normal(size=(5, 3)) * 2
    q, _ = np.linalg.qr(rng.normal(size=(3, 3)))
    a = Geometry.of(symbols, x)
    b = Geometry.of(("C", "H", "H", "F", "O"), (x[[0, 2, 1, 3, 4]] @ q) * [1, 1, -1] + 5)
    assert refine.shape(a) == pytest.approx(refine.shape(b))
    assert refine.rmsd(a, Geometry.of(symbols, x @ (q * np.sign(np.linalg.det(q))) + 3)) == pytest.approx(0, abs=1e-9)
    assert refine.rmsd(a, Geometry.of(symbols, x + rng.normal(size=(5, 3)))) > 0.3


def test_the_answer_says_when_a_window_nearly_dropped_a_survivor():
    block = {
        "stages": [{"in": 9}],
        "conformers": [{"heights": {"A": 4.6, "B": 0.0}}],
        "nearly_dropped": [{"conformer": "7", "level": "A", "height": 4.6, "window": 5.0}],
    }
    text = refine._sentence("m", block, ["A", "B"])
    assert "A alone would have picked another" in text and "close to the 5 window" in text


@pytest.mark.needs_ferric
def test_a_ladder_ends_where_a_direct_optimization_does(tmp_path, capsys):
    cfg = ladder(tmp_path / "p", 'levels = ["mmff94", "hf/sto-3g", "hf/6-31g"]\nconformers = 3')
    assert main(["run", str(cfg), "--out", str(tmp_path / "a")]) == 0
    assert "3 geometries came down to 1 at HF/6-31g" in capsys.readouterr().out
    rec = record_in(tmp_path / "a")
    [final] = rec["results"]["refine"]["molecules"]["water"]["conformers"]
    direct = levels._optimize(Level.parse("hf/6-31g"), WATER, "w", 100, None)
    assert final["energy_hartree"] == pytest.approx(direct["energy_hartree"], abs=2e-6)
    assert [s["kept"] for s in rec["results"]["refine"]["molecules"]["water"]["stages"]] == [1, 1, 1]
    [g] = parse_xyz((tmp_path / "a" / "water.xyz").read_text())
    assert refine.rmsd(g, Geometry.of(direct["symbols"], direct["coords"])) < 0.01
    assert {b["stage"]: b["task"] for b in rec["blocks"]} == {"optimize": "geometry_optimization"}


@pytest.mark.needs_ferric
def test_a_density_functional_level_is_ranked_on_the_pinned_grid(tmp_path):
    cfg = ladder(tmp_path / "p", 'levels = ["mmff94", "pbe/sto-3g"]\nconformers = 1')
    assert main(["run", str(cfg), "--out", str(tmp_path / "a")]) == 0
    [c] = record_in(tmp_path / "a")["results"]["refine"]["molecules"]["water"]["conformers"]
    geom = Geometry.of(c["geometry"]["symbols"], c["geometry"]["coords"])
    assert c["energy_hartree"] == levels._energy(Level.parse("pbe/sto-3g"), geom, "w")["energy_hartree"]


@pytest.mark.needs_ferric
def test_a_start_file_brings_its_own_geometries(tmp_path):
    bent = Geometry.of(WATER.symbols, [[0, 0, 0], [0, 0, 1.0], [0.98, 0, 0.1]])
    d = tmp_path / "p"
    cfg = ladder(d, 'levels = ["hf/sto-3g"]\nstart = "start.xyz"', molecules="")
    (d / "start.xyz").write_text(WATER.xyz() + bent.xyz())
    assert main(["run", str(cfg), "--out", str(tmp_path / "a")]) == 0
    assert (tmp_path / "a" / "start.xyz").exists()
    block = record_in(tmp_path / "a")["results"]["refine"]["molecules"]["start"]
    assert len(block["conformers"]) == 1 and "same conformer" in block["stages"][0]["dropped"][0]["why"]
    apart = Geometry.of(WATER.symbols, [[0, 0, 0], [0, 0, 1.0], [0, 0, 4.0]])
    (d / "start.xyz").write_text(WATER.xyz() + apart.xyz())
    assert main(["run", str(cfg), "--plan"]) == 2  # two different molecules are not two conformers


def test_a_geometry_whose_bonds_changed_or_that_failed_is_dropped_by_name(tmp_path, monkeypatch, capsys):
    real = levels._optimize
    apart = {
        "symbols": ["O", "H", "H"],
        "coords": [[0, 0, 0], [0, 0, 0.96], [3, 0, 0]],
        "energy_hartree": -9.0,
        "steps": 1,
    }

    def some_go_wrong(level, geom, label, max_steps, mol):
        if label == "water 1":
            return apart
        if label == "water 2":
            raise CalculationError(f"{label}: the optimization did not converge in 200 steps")
        return real(level, geom, label, max_steps, mol)

    monkeypatch.setattr(levels, "_optimize", some_go_wrong)
    cfg = ladder(tmp_path / "p", 'levels = ["mmff94"]\nconformers = 3')
    assert main(["run", str(cfg), "--out", str(tmp_path / "a")]) == 0
    out = capsys.readouterr().out
    assert "lost 1: its bonds changed" in out and "lost 2: water 2: the optimization did not converge" in out
    [c] = record_in(tmp_path / "a")["results"]["refine"]["molecules"]["water"]["conformers"]
    assert c["conformer"] == "3"  # not the broken one, though its energy was far below

    monkeypatch.setattr(levels, "_optimize", lambda *a: apart)
    assert main(["run", str(cfg), "--out", str(tmp_path / "b")]) == 3
    assert "nothing survived MMFF94" in capsys.readouterr().err


@pytest.mark.skipif(xtb_path() is None, reason="needs the xtb binary")
def test_gfn2_optimizes_to_its_own_minimum():
    out = levels._optimize(Level.parse("gfn2"), WATER, "w", 200, None)
    geom = Geometry.of(out["symbols"], out["coords"])
    _, g = xtb_energy_gradient(geom.symbols, geom.coords)
    assert out["steps"] >= 1 and np.max(np.abs(g)) < 1e-3
    assert out["energy_hartree"] < levels._energy(Level.parse("gfn2"), WATER, "w")["energy_hartree"]


# ---- the reaction path -----------------------------------------------------------------------------------------

RELAY = EXAMPLES / "proton-relay"
HCN = Geometry.of(("C", "N", "H"), [[0, 0, 0], [0, 0, 1.15], [0, 0, -1.07]])
HNC = Geometry.of(("C", "N", "H"), [[0, 0, 0], [0, 0, 1.17], [0, 0.1, 2.16]])


def hydrogen_exchange(x: np.ndarray) -> tuple[float, np.ndarray]:
    """H + H2 -> H2 + H on the London-Eyring-Polanyi-Sato surface (Hartree, Angstrom), gradient by differences. Its
    saddle is where symmetry puts it, with both bonds equal."""

    def energy(y: np.ndarray) -> float:
        coulomb, exchange = [], []
        for i, j, d, s in ((0, 1, 4.746, 0.05), (1, 2, 4.746, 0.05), (0, 2, 3.445, 0.05)):
            e = math.exp(-1.942 * (float(np.linalg.norm(y[i] - y[j])) - 0.742))
            coulomb.append(d / 2 * (1.5 * e * e - e) / (1 + s))
            exchange.append(d / 4 * (e * e - 6 * e) / (1 + s))
        a, b, c = exchange
        return (sum(coulomb) - math.sqrt(a * a + b * b + c * c - a * b - b * c - a * c)) / 27.2114

    g = np.zeros_like(x)
    for k in np.ndindex(*x.shape):
        up, down = x.copy(), x.copy()
        up[k] += 1e-4
        down[k] -= 1e-4
        g[k] = (energy(up) - energy(down)) / 2e-4
    return energy(x), g


def test_driven_bonds_move_together_in_small_steps():
    """One bond breaks while the other forms: halfway, both are the same amount too long."""
    start, end = np.array([1.0, 2.6]), np.array([2.4, 1.0])
    steps = scan.lengths_between(start, end)
    assert np.allclose(steps[-1], end)
    path = np.array([start, *steps])
    assert np.abs(np.diff(path, axis=0)).max() <= scan.LENGTH_STEP + 1e-9
    assert (np.diff(path[:, 0]) > 0).all() and (np.diff(path[:, 1]) < 0).all()
    middle = path[np.argmin(np.abs(path[:, 0] - path[:, 1]))]
    assert middle == pytest.approx([1.2, 1.2], abs=0.06)  # 0.3 ln 2 past a full bond


def test_a_scan_passes_over_the_saddle_and_stops():
    start = np.array([[0, 0, 0], [0, 0, 0.742], [0, 0.4, 2.4]])
    end = np.array([[0, 0.4, -1.658], [0, 0, 0], [0, 0, 0.742]])
    energy, reach = hydrogen_exchange(start)[0], np.full((3, 3), 0.62)
    out = scan.scan(start, end, [(0, 1), (1, 2)], energy, hydrogen_exchange, reach, 8)
    assert out.top < len(out.images) - 1 and np.allclose(out.images[0], start)
    a, b = (float(np.linalg.norm(out.guess[i] - out.guess[1])) for i in (0, 2))
    assert a == pytest.approx(b, abs=0.12)
    line = [hydrogen_exchange(np.array([[0, 0, -r], [0, 0, 0], [0, 0, r]]))[0] for r in np.linspace(0.8, 1.2, 81)]
    assert abs(hydrogen_exchange(out.guess)[0] - min(line)) < 2 / HARTREE_TO_KCAL


def test_only_the_driven_bonds_are_held():
    """A bent H3 with both bonds held straightens, which is where the surface wants it."""
    bent = np.array([[0, 0, -0.93], [0.35, 0, 0], [0, 0, 0.93]])
    want = np.array([0.93, 0.93])
    energy, x = scan.relax_held(bent, [(0, 1), (1, 2)], want, hydrogen_exchange, np.full((3, 3), 0.62), 25)
    assert [np.linalg.norm(x[i] - x[1]) for i in (0, 2)] == pytest.approx([0.93, 0.93], abs=0.03)
    assert np.linalg.norm(x[0] - x[2]) == pytest.approx(1.86, abs=0.05)
    assert energy == pytest.approx(hydrogen_exchange(x)[0])  # the springs are not in it
    assert energy < hydrogen_exchange(bent)[0]


def test_a_molecule_is_named_by_its_bonds_and_a_held_water_stays_a_water():
    [held] = levels.read_xyz(RELAY / "reactant-water.xyz")
    [alone], [water] = levels.read_xyz(RELAY / "reactant.xyz"), levels.read_xyz(RELAY / "water.xyz")
    assert levels.molecules(held) == levels.molecules(alone) + levels.molecules(water)
    assert levels.molecules(HCN) != levels.molecules(HNC)


TRANS_CYCLOHEXENE = """\
16
trans-cyclohexene, optimized at HF/STO-3G
C -1.06 1.20 0.13
C 0.38 0.82 0.42
C 0.86 -0.02 -0.50
C 0.64 -1.46 -0.11
C -0.95 -1.47 -0.23
C -1.71 -0.23 0.39
H -1.51 1.93 0.80
H -1.21 1.51 -0.90
H 0.54 0.55 1.46
H 0.60 0.18 -1.53
H 0.94 -1.67 0.92
H 1.06 -2.21 -0.77
H -1.19 -1.54 -1.29
H -1.35 -2.37 0.24
H -1.78 -0.37 1.46
H -2.73 -0.24 0.00
"""


def embedded(smiles: str) -> Geometry:
    from rdkit import Chem
    from rdkit.Chem import AllChem

    m = Chem.AddHs(Chem.MolFromSmiles(smiles))
    assert AllChem.EmbedMolecule(m, randomSeed=1) == 0
    return Geometry.of([a.GetSymbol() for a in m.GetAtoms()], m.GetConformer().GetPositions())


def test_isomers_with_the_same_bonds_are_told_apart_and_mirror_images_are_not():
    [twisted] = parse_xyz(TRANS_CYCLOHEXENE)
    ring = embedded("C1=CCCCC1")
    assert levels.molecules(twisted) == levels.molecules(ring)
    assert levels.isomer(twisted) != levels.isomer(ring)
    assert levels.isomer(embedded("C/C=C/C")) != levels.isomer(embedded("C/C=C\\C"))
    right, left, meso = (embedded(s) for s in ("C[C@H](O)[C@H](O)C", "C[C@@H](O)[C@@H](O)C", "C[C@H](O)[C@@H](O)C"))
    assert levels.isomer(right) == levels.isomer(left) != levels.isomer(meso)
    assert levels.isomer(embedded("CCO")) == levels.isomer(embedded("OCC"))
    assert levels.isomer(h2(3.0)) is None  # two lone atoms: nothing to say, not a wrong answer


def reaction_config(d: Path, body: str = "", catalyst: str = "", ends=(HCN, HNC)) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    for name, g in zip(("a.xyz", "b.xyz"), ends, strict=True):
        (d / name).write_text(g.xyz())
    for name in ("water.xyz", "reactant-water.xyz", "product-water.xyz"):
        (d / name).write_text((RELAY / name).read_text())
    body = body if "level" in body.replace("levels", "") else body + '\nlevel = "hf/sto-3g"'
    cfg = d / "pipeline.toml"
    cfg.write_text(f'campaign = "r"\n[reaction]\nreactant = "a.xyz"\nproduct = "b.xyz"\n{body}\n{catalyst}')
    return cfg


@pytest.mark.needs_ferric
@pytest.mark.parametrize(
    ("body", "catalyst", "ends", "why"),
    [
        ('level = "pbe-d3bj/def2-svp"', "", (HCN, HNC), "without dispersion"),
        ('level = "rimp2/cc-pvdz"', "", (HCN, HNC), "without dispersion"),
        ('search = "mmff94"', "", (HCN, HNC), "'gfn2'"),
        ("images = 9", "", (HCN, HNC), "unknown key"),
        ('energies = ["hf/sto-3g"]', "", (HCN, HNC), "already"),
        ("charge = 1", "", (HCN, HNC), "closed-shell"),
        ("", "", (HCN, HCN), "nothing reacts"),
        ("", "", (HCN, Geometry.of(("N", "C", "H"), HNC.coords)), "same order"),
        ("", '[catalyst]\nmolecule = "water.xyz"', (HCN, HNC), "needs `reactant`"),
        (
            "",
            '[catalyst]\nmolecule = "water.xyz"\nreactant = "reactant-water.xyz"\nproduct = "product-water.xyz"',
            (HCN, HNC),
            "different reactions",
        ),
    ],
)
def test_a_path_that_cannot_be_found_is_refused_before_any_work(body, catalyst, ends, why, tmp_path, capsys):
    assert main(["run", str(reaction_config(tmp_path, body, catalyst, ends)), "--plan"]) == 2
    assert why in capsys.readouterr().err


@pytest.mark.needs_ferric
def test_a_path_ends_at_a_transition_state_that_joins_the_two_ends(tmp_path, capsys):
    import ferric

    cfg = reaction_config(tmp_path / "p", 'energies = ["hf/6-31g"]')
    store = ["--stage-cache", str(tmp_path / "store")]
    assert main(["run", str(cfg), "--out", str(tmp_path / "a"), *store]) == 0
    assert "followed downhill both ways" in capsys.readouterr().out
    rec = record_in(tmp_path / "a")
    path = rec["results"]["reaction"]["paths"]["uncatalysed"]
    g = path["geometries"]["transition_state"]
    [ts] = parse_xyz((tmp_path / "a" / "uncatalysed-transition-state.xyz").read_text())
    assert np.allclose(ts.array, g["coords"], atol=1e-9)
    freq = ferric.run_frequencies(levels._molecule(ts, "ts"), "sto-3g")
    assert sum(f < -100 for f in freq.frequencies) == 1
    b = path["barriers"]["HF/sto-3g"]
    assert b["forward"] > 30 and b["forward"] - b["reverse"] == pytest.approx(b["reaction"])
    assert set(path["barriers"]) == {"HF/sto-3g", "HF/6-31g"}
    assert {(d["atoms"], d["what"]) for d in path["distances"]} == {("C1-H3", "breaks"), ("N2-H3", "forms")}
    assert len(parse_xyz((tmp_path / "a" / "uncatalysed-path.xyz").read_text())) == 5
    assert {b["task"] for b in rec["blocks"]} == {
        "geometry_optimization",
        "reaction_path",
        "transition_state",
        "single_point",
    }
    assert main(["run", str(cfg), "--out", str(tmp_path / "b"), *store]) == 0
    calcs = record_in(tmp_path / "b")["results"]["calculations"]
    assert calcs["reused"] == calcs["total"] > 10


@pytest.mark.needs_ferric
def test_a_transition_state_of_something_else_fails_the_run_and_is_named(tmp_path, monkeypatch, capsys):
    def nowhere(level, geom, label, mode, max_steps):  # both sides slide back to the reactant
        end = {"coords": [list(r) for r in HCN.coords], "energy_hartree": 0.0, "steps": 1}
        return {"energy_hartree": 0.0, "ends": [end, end]}

    monkeypatch.setattr(levels, "_downhill", nowhere)
    assert main(["run", str(reaction_config(tmp_path / "p")), "--out", str(tmp_path / "a")]) == 3
    err = capsys.readouterr().err
    assert "joins" in err and "as given" in err and "Traceback" not in err


@pytest.mark.needs_ferric
def test_a_path_to_another_isomer_fails_the_run(tmp_path, monkeypatch, capsys):
    """Butadiene and ethylene numbered crosswise lead to trans-cyclohexene, 77 kcal/mol above the cyclohexene given."""
    answers = iter(["cis", "cis", "trans", "cis"])  # each foot, then the end it should be
    monkeypatch.setattr(reaction, "isomer", lambda geom: next(answers))
    assert main(["run", str(reaction_config(tmp_path / "p")), "--out", str(tmp_path / "a")]) == 3
    err = capsys.readouterr().err
    assert "another isomer of the product" in err and "Traceback" not in err


@pytest.mark.needs_ferric
def test_a_saddle_search_is_judged_without_the_force_that_only_turns_the_molecule(monkeypatch):
    """ferric's own test counts it, and on a functional's grid it never goes away (`levels._saddle`)."""
    turn = np.cross([0, 0, 1.0], WATER.array - WATER.array.mean(0))
    assert np.abs(turn).max() > 0.1
    from rdkit import Chem

    m = np.array([Chem.GetPeriodicTable().GetAtomicWeight(s) for s in WATER.symbols])[:, None]
    centred = WATER.array - (m * WATER.array).sum(0) / m.sum()
    torque = m * np.cross([0, 0, 1.0], centred)  # a mass-weighted turn: what no internal step can remove
    stretch = np.array([[0, 0, -1.0], [0, 0, 1.0], [0, 0, 0]])
    assert np.abs(levels._internal(torque, WATER)).max() < 1e-9
    assert np.allclose(levels._internal(torque + stretch, WATER), levels._internal(stretch, WATER))
    assert np.abs(levels._internal(stretch, WATER)).max() > 0.5


@pytest.mark.skipif(xtb_path() is None, reason="needs the xtb binary")
@pytest.mark.needs_ferric
def test_gfn2_can_make_the_guess(tmp_path):
    cfg = reaction_config(tmp_path / "p", 'search = "gfn2"')
    assert main(["run", str(cfg), "--out", str(tmp_path / "a")]) == 0
    b = record_in(tmp_path / "a")["results"]["reaction"]["paths"]["uncatalysed"]["barriers"]["HF/sto-3g"]
    ref = reaction_config(tmp_path / "q")
    assert main(["run", str(ref), "--out", str(tmp_path / "b")]) == 0
    other = record_in(tmp_path / "b")["results"]["reaction"]["paths"]["uncatalysed"]["barriers"]["HF/sto-3g"]
    assert b["forward"] == pytest.approx(other["forward"], abs=0.05)
