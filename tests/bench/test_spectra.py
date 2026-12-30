"""An excited-state run's spectra: the roots `run_view.spectra` reads, what it refuses, the figure and the routes.

Data source: the shipped azo-dyes run (a real `smeltery run`), whose `excited.jsonl` is read here as JSON, not through
the code under test.
"""

from __future__ import annotations

import json
import math
import shutil
from pathlib import Path

import pytest

import smeltery
from bench.conftest import record_path, run_id_of
from smeltery.excited import HC_EV_NM, Spectrum, broadened_spectrum
from smeltery.gui.results import load_run, spectra
from smeltery.gui.views.spectrum import spectrum_figure

SHIPPED = Path(smeltery.__file__).parent / "prebuilt" / "azo-dyes" / "run"


@pytest.fixture
def dyes(tmp_path):
    return Path(shutil.copytree(SHIPPED, tmp_path / "dyes" / "out"))


def _lines(out: Path) -> list[dict]:
    return [json.loads(ln) for ln in (out / "excited.jsonl").read_text().splitlines()]


def _write(out: Path, rows: list[dict]) -> None:
    (out / "excited.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))


def _edit(out: Path, change) -> None:
    p = record_path(out)
    rec = json.loads(p.read_text())
    change(rec["results"])
    p.write_text(json.dumps(rec))


def _two_conformers(out: Path, name: str) -> list[float]:
    """Give `name` a second conformer, its roots 0.1 eV higher, in both files. Returns the second's energies."""
    rows = _lines(out)
    (row,) = [r for r in rows if r["name"] == name]
    exc = row["excitations"]
    second = [e + 0.1 for e in exc["energies_eV"][0]]
    exc["energies_eV"].append(second)
    exc["oscillator_strengths"].append(list(exc["oscillator_strengths"][0]))
    _write(out, rows)

    def change(results):
        q = results["per_pose"][name]
        for k in ("S1_eV", "E_max_eV"):
            q[k].append(q[k][0] + 0.1)
        for k in ("f_S1", "f_max", "target_offset_nm"):
            q[k].append(q[k][0])
        for k in ("lambda_max_nm", "lambda_calibrated_nm"):
            q[k].append(HC_EV_NM / q["E_max_eV"][1])

    _edit(out, change)
    return second


# ---------------------------------------------------------------------------------------------------- the data layer


def test_every_recorded_root_is_read_and_the_band_is_the_recorded_one(dyes):
    run = load_run(dyes)
    got = spectra(run)
    assert [s["candidate"] for s in got] == list(run.candidates)
    raw = {r["name"]: r for r in _lines(dyes)}
    for s in got:
        (c,) = s["conformers"]
        exc = raw[s["candidate"]]["excitations"]
        assert c["energies_eV"] == exc["energies_eV"][0]
        assert c["oscillator_strengths"] == exc["oscillator_strengths"][0]
        want = run.record["results"]["per_pose"][s["candidate"]]["E_max_eV"][0]
        assert c["energies_eV"][c["band_root"]] == pytest.approx(want)
    # the first BRIGHT root, not the first: this dye's two lowest are dark, so the test would notice "root 1 always"
    assert {s["candidate"]: s["conformers"][0]["band_root"] for s in got}["sulfo-quin-cooh"] == 2


def test_a_run_without_the_step_has_no_spectra(run_dir):
    run = load_run(run_dir)
    assert not run.has_spectra
    with pytest.raises(ValueError, match="no excited-state step"):
        spectra(run)


def _drop_a_molecule(out):
    _write(out, _lines(out)[1:])


def _move_a_band(out):
    rows = _lines(out)
    rows[0]["excitations"]["energies_eV"][0][0] += 0.01
    _write(out, rows)


def _name_a_file_outside(out):
    shutil.copy(out / "excited.jsonl", out.parent / "elsewhere.jsonl")
    _edit(out, lambda r: r["excited_records"].update(file="../elsewhere.jsonl"))


@pytest.mark.parametrize(
    ("break_it", "says"),
    [
        (lambda out: (out / "excited.jsonl").unlink(), "cannot read the recorded spectra"),
        (_drop_a_molecule, "does not hold this run's molecules"),
        (_move_a_band, "are not the run record's"),
        (_name_a_file_outside, "outside the run directory"),
        (lambda out: (out / "excited.jsonl").write_text("{not json\n"), "cannot read the recorded"),
    ],
    ids=["missing", "other molecules", "other roots", "outside", "not json"],
)
def test_a_file_that_is_not_this_runs_is_refused(dyes, client_for, break_it, says):
    break_it(dyes)
    with pytest.raises(ValueError, match=says):
        spectra(load_run(dyes))
    c, _ = client_for(dyes)
    for route in ("spectra", "spectrum?candidate=br-btz"):
        r = c.get(f"/api/runs/{run_id_of(c)}/{route}")
        assert r.status_code == 409 and says in r.json()["reason"]


# ---------------------------------------------------------------------------------------------------- the figure


def _figure(out: Path, candidate: str, **kw) -> dict:
    run = load_run(out)
    return json.loads(spectrum_figure(spectra(run), run, candidate, **kw).to_json())


def _trace(fig: dict, name: str) -> dict:
    (t,) = [t for t in fig["data"] if t.get("name") == name]
    return t


def _shapes(fig: dict) -> dict:
    return {s["name"]: s for s in fig["layout"]["shapes"]}


def test_the_sticks_are_the_roots_and_the_curve_is_their_broadening(dyes):
    fig = _figure(dyes, "br-btz", fwhm_eV=0.2)
    (exc,) = [r["excitations"] for r in _lines(dyes) if r["name"] == "br-btz"]
    e, f = exc["energies_eV"][0], exc["oscillator_strengths"][0]
    heads = [
        *zip(*(_trace(fig, "read as the band")[k] for k in "xy"), strict=True),
        *zip(*(_trace(fig, "computed excitation")[k] for k in "xy"), strict=True),
    ]
    assert sorted(heads) == pytest.approx(sorted((HC_EV_NM / a, b) for a, b in zip(e, f, strict=True)))
    curve = _trace(fig, "br-btz")
    want = broadened_spectrum([Spectrum(tuple(e), tuple(f))], curve["x"], 0.2)
    assert curve["y"] == pytest.approx(list(want), abs=1e-5)
    assert _trace(fig, "meo-btz-nme2 (parent)")  # the parent is there to compare with


def test_the_marks_are_the_target_the_ranked_band_and_the_floor(dyes):
    def shift(results):
        results["calibration"]["shift_nm"] = 25.0
        for q in results["per_pose"].values():
            q["lambda_calibrated_nm"] = [v + 25.0 for v in q["lambda_max_nm"]]

    before = _figure(dyes, "br-btz")
    _edit(dyes, shift)
    run = load_run(dyes)
    fig = _figure(dyes, "br-btz")
    band = run.record["results"]["per_pose"]["br-btz"]["lambda_max_nm"][0] + 25.0
    marks = _shapes(fig)
    assert marks["target"]["x0"] == marks["target"]["x1"] == 520.0
    assert marks["band"]["x0"] == pytest.approx(band)
    assert (marks["band-floor"]["x0"], marks["band-floor"]["x1"]) == pytest.approx((band - run.floor, band + run.floor))
    assert any("+25.0 calibration" in a["text"] for a in fig["layout"]["annotations"])
    # the shift was measured on bands: it moves the mark, and neither the curve's height at 400 nm nor a stick
    for f in (before, fig):
        c = _trace(f, "br-btz")
        f["at_400"] = c["y"][c["x"].index(400)]
    assert fig["at_400"] == before["at_400"]
    assert _trace(fig, "read as the band")["x"] == _trace(before, "read as the band")["x"]


def test_past_the_highest_root_is_marked_as_not_computed(dyes):
    second = _two_conformers(dyes, "br-btz")
    first = [e - 0.1 for e in second]
    fig = _figure(dyes, "br-btz")
    # the curve is whole only where EVERY conformer has roots, so it stops at the lower of the two highest
    assert _shapes(fig)["not-computed"]["x1"] == pytest.approx(HC_EV_NM / max(first))
    assert len(_trace(fig, "read as the band")["x"]) == 2


def test_conformers_average_into_one_curve_and_recorded_weights_count(dyes):
    second = _two_conformers(dyes, "br-btz")
    rows = _lines(dyes)
    (row,) = [r for r in rows if r["name"] == "br-btz"]
    first, f = row["excitations"]["energies_eV"][0], row["excitations"]["oscillator_strengths"][0]
    both = [Spectrum(tuple(first), tuple(f)), Spectrum(tuple(second), tuple(f))]
    even = _trace(_figure(dyes, "br-btz"), "br-btz")
    assert even["y"] == pytest.approx(list(broadened_spectrum(both, even["x"], 0.3)), abs=1e-5)
    row["geometry"]["weights"] = [0.9, 0.1]
    _write(dyes, rows)
    uneven = _trace(_figure(dyes, "br-btz"), "br-btz")
    assert uneven["y"] == pytest.approx(list(broadened_spectrum(both, even["x"], 0.3, [0.9, 0.1])), abs=1e-5)
    assert uneven["y"] != even["y"]


def test_the_axes_are_the_same_for_every_molecule_and_width(dyes):
    def axes(**kw):
        lay = _figure(dyes, **kw)["layout"]
        return lay["xaxis"]["range"], lay["yaxis2"]["range"]

    want = axes(candidate="br-btz")
    assert all(axes(candidate=n) == want for n in load_run(dyes).candidates)
    assert axes(candidate="br-btz", fwhm_eV=1.0) == want


def test_a_root_without_an_oscillator_strength_is_listed_and_not_drawn(dyes, client_for):
    rows = _lines(dyes)
    rows[1]["excitations"]["oscillator_strengths"][0][4] = None
    _write(dyes, rows)
    name = rows[1]["name"]
    fig = _figure(dyes, name)
    assert len(_trace(fig, "computed excitation")["x"]) == len(rows[1]["excitations"]["energies_eV"][0]) - 2
    assert all(math.isfinite(v) for v in _trace(fig, name)["y"])
    c, _ = client_for(dyes)
    got = c.get(f"/api/runs/{run_id_of(c)}/spectra").json()
    (mol,) = [m for m in got["molecules"] if m["candidate"] == name]
    assert mol["conformers"][0][4]["oscillator_strength"] is None


# ---------------------------------------------------------------------------------------------------- the routes


def test_the_spectra_route_says_what_the_files_say(dyes, client_for):
    c, _ = client_for(dyes)
    got = c.get(f"/api/runs/{run_id_of(c)}/spectra").json()
    results = json.loads(record_path(dyes).read_text())["results"]
    raw = {r["name"]: r for r in _lines(dyes)}
    assert got["target_nm"] == 520.0 and got["parent"] == "meo-btz-nme2"
    assert got["shift_nm"] == results["calibration"]["shift_nm"]
    assert got["method"] == raw["br-btz"]["method_tier"]["id"]
    assert [m["candidate"] for m in got["molecules"]] == results["candidate_order"]
    for m in got["molecules"]:
        q = results["per_pose"][m["candidate"]]
        assert m["lambda_max_nm"] == pytest.approx(q["lambda_max_nm"][0])
        assert m["band_nm"] == pytest.approx(q["lambda_calibrated_nm"][0])
        assert m["target_offset_nm"] == pytest.approx(q["target_offset_nm"][0])
        (roots,) = m["conformers"]
        assert [r["energy_eV"] for r in roots] == raw[m["candidate"]]["excitations"]["energies_eV"][0]
        (band,) = [r for r in roots if r["is_band"]]
        assert band["wavelength_nm"] == pytest.approx(m["lambda_max_nm"])


def test_the_spectrum_route_is_the_builders_figure_and_dark_has_no_light_chrome(dyes, client_for):
    from bench.test_figures import UNDRAWN, _colours
    from smeltery.gui.views import _style

    c, _ = client_for(dyes)
    url = f"/api/runs/{run_id_of(c)}/spectrum"
    light = c.get(url, params={"candidate": "br-btz", "fwhm_eV": 0.4}).json()
    assert light == _figure(dyes, "br-btz", fwhm_eV=0.4)
    dark = c.get(url, params={"candidate": "br-btz", "fwhm_eV": 0.4, "theme": "dark"}).json()
    chrome = {k.lower() for k in _style.DARK}
    left = [(p, v) for p, v in _colours(dark) if v in chrome and not any(u in p for u in UNDRAWN)]
    assert left == []


@pytest.mark.parametrize(
    ("params", "status"),
    [
        ({"candidate": "nobody"}, 400),
        ({"candidate": "br-btz", "fwhm_eV": 0}, 422),
        ({"candidate": "br-btz", "fwhm_eV": 5}, 422),
        ({}, 422),
    ],
)
def test_a_spectrum_that_cannot_be_drawn_is_refused(dyes, client_for, params, status):
    c, _ = client_for(dyes)
    assert c.get(f"/api/runs/{run_id_of(c)}/spectrum", params=params).status_code == status


def test_only_an_excited_state_run_says_it_has_spectra(dyes, run_dir, client_for):
    c, _ = client_for(dyes)
    assert c.get(f"/api/runs/{run_id_of(c)}").json()["has_spectra"] is True
    c, _ = client_for(run_dir)
    assert c.get(f"/api/runs/{run_id_of(c)}").json()["has_spectra"] is False
    r = c.get(f"/api/runs/{run_id_of(c)}/spectra")
    assert r.status_code == 409 and "no excited-state step" in r.json()["reason"]


# ---------------------------------------------------------------------------------------------------- the trace


def test_a_dye_traces_to_the_numbers_the_cut_ranked(dyes, client_for):
    """The trace read `dE_int` whatever the run ranked on, so every dye of every excited-state run answered 409."""
    c, _ = client_for(dyes)
    rec = json.loads(record_path(dyes).read_text())
    res = rec["results"]
    for name, want in res["paired_ddE"].items():
        r = c.get(f"/api/runs/{run_id_of(c)}/lineage", params={"candidate": name})
        assert r.status_code == 200, r.text
        j = r.json()
        assert (j["quantity"], j["unit"], j["paired"]) == ("target_offset_nm", "nm", False)
        assert (j["mean"], j["sem"], j["n"]) == (want["mean"], want["sem"], want["n"])
        (row,) = j["poses"]
        assert row["value"] == res["per_pose"][name]["target_offset_nm"][0]
        assert row["parent_value"] == res["per_pose"][rec["inputs"]["parent"]]["target_offset_nm"][0]
        assert row["difference"] is None
        assert j["field"] is None and "field.provenance" not in j["missing"]  # it has no pocket to have one
        (step,) = j["steps"]
        assert step["stage"] == "excited_states" and step["settings"]["functional"] == "b3lyp"


def test_a_dye_with_more_conformers_than_the_parent_still_traces(dyes, client_for):
    _two_conformers(dyes, "br-btz")
    c, _ = client_for(dyes)
    r = c.get(f"/api/runs/{run_id_of(c)}/lineage", params={"candidate": "br-btz"})
    assert r.status_code == 200, r.text
    assert [(p["value"] is None, p["parent_value"] is None) for p in r.json()["poses"]] == [
        (False, False),
        (False, True),
    ]
