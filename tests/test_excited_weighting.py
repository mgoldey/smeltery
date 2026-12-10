"""Boltzmann weighting of a molecule's conformers (`ExcitedStates(conformer_weighting="mmff-boltzmann")`).

Opt-in: the default (uniform) is what every earlier record is, so nothing about it may change.
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from smeltery import al
from smeltery.excited import (
    KCAL_PER_MOL_K,
    ExcitedStateError,
    ExcitedStates,
    Spectrum,
    boltzmann_weights,
    broadened_spectrum,
    conformers_with_energies,
)
from smeltery.excited_record import from_candidate, summarize
from smeltery.excited_screen import ExcitedScreen
from smeltery.model import Candidate

BUTANAL = "CCCC=O"  # flexible: three distinct conformers within a few kcal/mol


def tier(**kw) -> ExcitedStates:
    return ExcitedStates(preset="cis-sto3g", n_roots=3, n_conformers=3, seed=7, **kw)


# ---- the weighted summary ----------------------------------------------------------------------------------------


def test_uniform_weights_reproduce_the_unweighted_summary_exactly():
    xs = [3.1, 3.4, 2.9, 3.6]
    plain = summarize(xs)
    weighted = summarize(xs, [0.25] * 4)
    assert weighted["mean"] == pytest.approx(plain["mean"]) and weighted["sem"] == pytest.approx(plain["sem"])
    assert weighted["n"] == 4 and weighted["n_eff"] == pytest.approx(4.0)
    assert "n_eff" not in plain  # the unweighted label is exactly what it always was


def test_the_weighted_mean_and_standard_error_of_two_values():
    got = summarize([3.0, 4.0], [0.75, 0.25])
    assert got["mean"] == pytest.approx(3.25)
    sq = 0.75**2 + 0.25**2
    s2 = (0.75 * 0.25**2 + 0.25 * 0.75**2) / (1 - sq)  # reliability-weighted variance
    assert got["sem"] == pytest.approx(math.sqrt(s2 * sq)) and got["n_eff"] == pytest.approx(1 / sq)


def test_a_conformer_with_no_value_drops_out_and_the_rest_are_renormalized():
    got = summarize([3.0, math.nan, 4.0], [0.5, 0.3, 0.2])
    assert got["mean"] == pytest.approx((0.5 * 3.0 + 0.2 * 4.0) / 0.7) and got["n"] == 2
    assert summarize([math.nan, math.nan], [0.5, 0.5]) == {"mean": None, "sem": None, "n": 0, "n_eff": 0.0}


def test_one_dominant_conformer_leaves_no_spread_to_estimate():
    got = summarize([3.0, 4.0], [1.0, 0.0])
    assert got["mean"] == 3.0 and got["sem"] is None and got["n_eff"] == pytest.approx(1.0)


@pytest.mark.parametrize("weights", [[0.5, -0.1], [0.5, math.nan], [0.5, math.inf], [0.5]])
def test_a_bad_weight_is_an_error_not_a_quiet_fallback(weights):
    with pytest.raises(ValueError):
        summarize([3.0, 4.0], weights)


def test_weights_that_vanish_over_the_finite_values_are_an_error():
    with pytest.raises(ValueError, match="sum to zero"):
        summarize([3.0, math.nan], [0.0, 1.0])


# ---- the weights --------------------------------------------------------------------------------------------------


def test_boltzmann_weights_follow_the_energies():
    w = boltzmann_weights([0.0, 1.0, 3.0], 298.15)
    kt = KCAL_PER_MOL_K * 298.15
    assert sum(w) == pytest.approx(1.0) and w[0] > w[1] > w[2]
    assert w[1] / w[0] == pytest.approx(math.exp(-1.0 / kt)) and w[2] / w[0] == pytest.approx(math.exp(-3.0 / kt))
    assert boltzmann_weights([5.0, 5.0], 300.0) == pytest.approx([0.5, 0.5])
    hot = boltzmann_weights([0.0, 1.0], 3000.0)
    assert hot[1] / hot[0] > w[1] / w[0]  # a higher temperature flattens the weights


def test_the_embedded_conformers_carry_their_mmff_energies():
    poses, energies = conformers_with_energies(BUTANAL, 3, 7)
    assert energies is not None and len(energies) == len(poses) >= 2 and all(math.isfinite(e) for e in energies)


# ---- the tier -----------------------------------------------------------------------------------------------------


def test_the_default_is_uniform_and_leaves_ids_settings_and_records_as_they_were():
    t = tier()
    assert t.conformer_weighting == "uniform" and "conformers" not in t.method_tier()
    assert "conformer_weighting" not in t.settings() and "boltz" not in t.method_tier()["id"]


def test_the_weighting_is_part_of_the_tiers_identity():
    u, b = tier(), tier(conformer_weighting="mmff-boltzmann")
    assert b.method_tier()["id"] == u.method_tier()["id"] + "+boltz[298.15K]"
    assert b.method_tier()["conformers"] == {"weighting": "mmff-boltzmann", "temperature_K": 298.15}
    assert b.settings()["conformer_weighting"] == "mmff-boltzmann"
    assert ExcitedScreen(u).identity() != ExcitedScreen(b).identity()  # the cache never mixes the two
    assert ExcitedScreen(b)._key("CCC=O") != ExcitedScreen(
        tier(conformer_weighting="mmff-boltzmann", temperature_K=350.0)
    )._key("CCC=O")


@pytest.mark.parametrize(
    "kw, match",
    [
        ({"conformer_weighting": "nope"}, "conformer_weighting must be one of"),
        ({"conformer_weighting": "mmff-boltzmann", "temperature_K": 0.0}, "temperature_K must be positive"),
        ({"temperature_K": 350.0}, "only matters with"),
    ],
)
def test_a_bad_weighting_is_refused(kw, match):
    with pytest.raises(ValueError, match=match):
        tier(**kw)


def test_the_label_is_the_boltzmann_weighted_mean_of_the_conformers():
    t = tier(conformer_weighting="mmff-boltzmann")
    cand = Candidate(name="butanal", smiles=BUTANAL)
    t.run([cand], {})
    w = t.weights["butanal"]
    assert len(w) == len(cand.poses) >= 2 and sum(w) == pytest.approx(1.0)
    assert w == pytest.approx(boltzmann_weights(t.conformer_energies["butanal"], 298.15))
    rec = from_candidate(cand, t)
    s1 = cand.per_pose["S1_eV"]
    assert rec["labels"]["S1_eV"]["mean"] == pytest.approx(sum(wi * x for wi, x in zip(w, s1, strict=True)))
    assert rec["labels"]["S1_eV"]["n"] == len(s1) and rec["labels"]["S1_eV"]["n_eff"] <= len(s1)
    g = rec["geometry"]
    assert g["weighting"] == "mmff-boltzmann" and g["temperature_K"] == 298.15 and g["weights"] == pytest.approx(w)
    assert g["conformer_energies_kcal"] == pytest.approx(t.conformer_energies["butanal"])
    assert rec["method_tier"]["id"].endswith("+boltz[298.15K]")


def test_uniform_records_carry_no_weight_keys():
    t = tier()
    cand = Candidate(name="butanal", smiles=BUTANAL)
    t.run([cand], {})
    rec = from_candidate(cand, t)
    assert not {"weighting", "weights", "temperature_K"} & set(rec["geometry"])
    assert all("n_eff" not in v for v in rec["labels"].values())


def test_weights_refuse_conformers_that_carry_no_mmff_energies():
    t = tier(conformer_weighting="mmff-boltzmann")
    poses = conformers_with_energies(BUTANAL, 2, 7)[0]
    with pytest.raises(ExcitedStateError, match="needs MMFF94 energies"):
        t.run([Candidate(name="x", smiles=BUTANAL, poses=poses)], {})  # an upstream tier's poses have none


def test_spectra_handed_in_for_other_conformers_never_fall_back_to_uniform():
    t = tier(conformer_weighting="mmff-boltzmann")
    cand = Candidate(name="butanal", smiles=BUTANAL)
    t.run([cand], {})
    with pytest.raises(ValueError, match="never silently fall back"):
        from_candidate(cand, t, spectra=t.spectra["butanal"][:1])


# ---- the broadened band ---------------------------------------------------------------------------------------------


def test_the_broadened_band_takes_the_weights_and_the_default_is_unchanged():
    a, b = Spectrum((4.0,), (0.5,)), Spectrum((3.0,), (0.5,))
    grid = np.linspace(250.0, 600.0, 200)
    uniform = broadened_spectrum([a, b], grid)
    assert broadened_spectrum([a, b], grid, weights=[0.5, 0.5]) == pytest.approx(uniform)
    assert broadened_spectrum([a, b], grid, weights=[1.0, 0.0]) == pytest.approx(broadened_spectrum([a], grid))
    assert uniform == pytest.approx((broadened_spectrum([a], grid) + broadened_spectrum([b], grid)) / 2)
    with pytest.raises(ValueError, match="weights for"):
        broadened_spectrum([a, b], grid, weights=[1.0])


# ---- the loop -----------------------------------------------------------------------------------------------------


def test_the_loop_runs_with_boltzmann_weighting_and_the_cli_flags_reach_the_tier(tmp_path, capsys):
    pool = tmp_path / "pool.smi"
    pool.write_text("\n".join(["CCCC=O", "CCC=O", "CC=O", "CCCCC=O"]))
    out = tmp_path / "o"
    rc = al.al_main(
        [
            *["run", "--loop", "w", "--reference-smiles", "C=O", "--pool", str(pool)],
            *["--iterations", "1", "--batch", "2", "--excited", "cis-sto3g", "--quantity", "S1_eV"],
            *["--n-conformers", "3", "--conformer-weighting", "mmff-boltzmann", "--temperature-K", "350"],
            *["--out", str(out)],
        ]
    )
    assert rc == 0, capsys.readouterr().err
    import json

    rec = json.loads(next((out / "iter-000").glob("run-*.json")).read_text())
    assert rec["settings"]["conformer_weighting"] == "mmff-boltzmann" and rec["settings"]["temperature_K"] == 350.0
    assert rec["method_tier"]["id"].endswith("+boltz[350K]")
    first = json.loads((out / "iter-000" / "excited.jsonl").read_text().splitlines()[0])
    assert first["geometry"]["weighting"] == "mmff-boltzmann" and first["geometry"]["temperature_K"] == 350.0
