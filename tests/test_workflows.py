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
from smeltery.workflows import benchmark_set, levels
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
