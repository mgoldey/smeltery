"""Replay the azo-dye calibration through smeltery's own decision rules: no quantum chemistry, about a second.

The 58 spectra in campaigns/azo_calib/data/calib2.jsonl were computed with the ExcitedStates tier (TDA-B3LYP/def2-SVP,
IEF-PCM, 12 roots) for 13 azo dyes in the solvents they were measured in (29 dye-solvent pairs, Joung et al.
chromophore database), on two geometries: the tier's MMFF conformer and a PBE/def2-SVP optimisation of it. This script
reads them back and walks the three things smeltery claims to do:

1. Calibrate. Each geometry and band rule is scored against experiment, per dye (a dye measured in several solvents
   counts once). Only one combination is good enough to use, and that is the one the tier now carries a floor for
   (`excited.CALIBRATED_FLOORS`).
2. Refuse what it has not measured. A cut on a tier with no measured floor raises `UnmeasuredFloorError`; the
   calibrated tier hands the cut its 31 nm floor.
3. Rank only what it can resolve. `funnel.cut` orders the dyes by computed band at that floor. The check is against
   experiment: the pairs the cut separates should mostly be in the measured order, and the pairs it refuses to order
   should be close to a coin flip. A ranking without the floor is shown beside it.

    python examples/azo_dye_demo.py [--json OUT.json]

One line of step 1 is unexplained and deliberately not used: on MMFF geometries S1 orders the 13 dyes almost
perfectly (Spearman +0.97) while sitting 165 nm too red on average and up to ~490 nm for the benzothiazolyl dyes,
which are not physical band positions. It may be a spurious low state that tracks push-pull strength; it is a
hypothesis to test on dyes outside this set, not a cheap tier.

What it is not: the floor is in-sample (measured on the same 13 dyes it is then used on) and covers one chromophore
family. A dye's value here is one optimised geometry, so its SEM is 0 and the floor is the cut's only uncertainty.
"""

from __future__ import annotations

import argparse
import itertools
import json
import math
from pathlib import Path

import numpy as np

from smeltery.excited import ExcitedStates, Spectrum, absorption_max
from smeltery.funnel import UnmeasuredFloorError, cut
from smeltery.model import Measurement

DATA = Path(__file__).resolve().parents[1] / "campaigns" / "azo_calib" / "data" / "calib2.jsonl"

#: The calculation the records were made with, at the settings the calibration chose.
CALIBRATED = dict(
    preset="tda-b3lyp-svp", n_roots=12, band="first", f_bright=0.1, geometry_optimization="pbe-svp", solvent="any"
)
GEOMETRY_NAMES = {"pbe-opt": "PBE-optimised", "mmff": "MMFF conformer"}
BANDS = {"first bright (f >= 0.1)": ("first", 0.1), "brightest": ("brightest", 0.01), "S1": None}

LABEL = {
    "CN(CCO)c1ccc(N=Nc2ccc([N+](=O)[O-])cc2)cc1": "Nitro aminoazobenzene",
    "COc1ccc2nc(N=Nc3ccc(N(C)C)cc3)sc2c1": "Methoxy-benzothiazolyl (NMe2)",
    "CCN(CC)c1ccc(N=Nc2nc3ccc(Br)cc3s2)cc1": "Bromo-benzothiazolyl",
    "OCc1cc(N=Nc2ccc(-c3cccs3)cc2F)ccc1O": "Thienyl hydroxy-azo",
    "CC(=O)c1ccc(N=Nc2ccc(Nc3ccccc3)cc2)cc1": "Acetyl anilino-azobenzene",
    "CCN(CC)c1ccc(N=Nc2nc3ccc(OC)cc3s2)cc1": "Methoxy-benzothiazolyl (NEt2)",
    "CCN(CC)c1ccc(N=Nc2nc3ccc([N+](=O)[O-])cc3s2)cc1": "Nitro-benzothiazolyl",
    "CCOC(=O)c1ccc2nc(N=Nc3ccc(N(CC)CC)cc3)sc2c1": "Ester-benzothiazolyl",
    "COc1ccc(N=Nc2c(O)c3ccccc3n(C)c2=O)c(S(=O)(=O)O)c1": "Sulfo-quinolone (methoxy)",
    "Cn1c(=O)c(N=Nc2cc(S(=O)(=O)O)ccc2C(=O)O)c(O)c2ccccc21": "Sulfo-quinolone (carboxy)",
    "CCN(CC)c1ccc(N=Nc2cc3c(=O)[nH][nH]c(=O)c3cc2[N+](=O)[O-])cc1": "Nitro-phthalazinedione A",
    "CCN(CC)c1ccc(N=Nc2ccc3c(=O)[nH][nH]c(=O)c3c2[N+](=O)[O-])cc1": "Nitro-phthalazinedione B",
    "OCc1cc(N=Nc2ccc(-c3ccc4ccccc4c3)cc2F)ccc1O": "Naphthyl hydroxy-azo",
}


def load() -> list[dict]:
    return [r for r in map(json.loads, DATA.read_text().splitlines()) if "error" not in r]


def band_nm(rec: dict, band: tuple[str, float] | None) -> float:
    spec = Spectrum(tuple(rec["energies_eV"]), tuple(rec["f"]))
    if band is None:
        return 1239.841984 / spec.energies_eV[0]
    return absorption_max(spec, f_bright=band[1], rule=band[0])[0]


def per_dye(records: list[dict], geometry: str, band) -> dict[str, tuple[float, float]]:
    """`{dye: (computed, measured)}`, each averaged over the solvents the dye was measured in. A dye with no root the
    band rule accepts (no bright root in the window) in some solvent is left out: it has no computed band."""
    acc: dict[str, list[tuple[float, float]]] = {}
    for r in records:
        if r["geometry"] == geometry:
            acc.setdefault(LABEL[r["smiles"]], []).append((band_nm(r, band), r["exp_nm"]))
    return {
        d: (float(np.mean([c for c, _ in v])), float(np.mean([x for _, x in v])))
        for d, v in acc.items()
        if all(math.isfinite(c) for c, _ in v)
    }


def spearman(a: list[float], b: list[float]) -> float:
    ra, rb = np.argsort(np.argsort(a)), np.argsort(np.argsort(b))
    return float(np.corrcoef(ra, rb)[0, 1])


def calibrate(records: list[dict]) -> list[dict]:
    rows = []
    for geometry, (band_name, band) in itertools.product(GEOMETRY_NAMES, BANDS.items()):
        dyes = per_dye(records, geometry, band)
        err = [c - x for c, x in dyes.values()]
        rows.append(
            {
                "geometry": GEOMETRY_NAMES[geometry],
                "band": band_name,
                "dyes": len(dyes),
                "mae_nm": float(np.mean(np.abs(err))),
                "bias_nm": float(np.mean(err)),
                "spearman": spearman([c for c, _ in dyes.values()], [x for _, x in dyes.values()]),
            }
        )
    return rows


def ranking(dyes: dict[str, tuple[float, float]], floor: float) -> dict:
    """Cut the dyes reddest-first at `floor` and check every pair against experiment."""
    # The cut keeps the LOWEST values, so the band is negated: keep=3 asks for the three reddest dyes.
    m = {d: Measurement(-c, 0.0, 1, (-c,), "nm") for d, (c, _) in dyes.items()}
    res = cut(m, keep=3, z=2.0, floor=floor)
    tally = {"resolved": 0, "resolved_right": 0, "unresolved": 0, "unresolved_right": 0}
    for a, b in itertools.combinations(dyes, 2):
        (ca, xa), (cb, xb) = dyes[a], dyes[b]
        right = (ca - cb) * (xa - xb) > 0
        kind = "resolved" if abs(ca - cb) > floor else "unresolved"
        tally[kind] += 1
        tally[f"{kind}_right"] += int(right)
    return {
        "floor_nm": floor,
        "groups": res.groups,
        "survivors": res.survivors,
        "unranked_at_boundary": res.unranked_at_boundary,
        **tally,
    }


def pct(k: int, n: int) -> str:
    return f"{k}/{n} ({100 * k / n:.0f}%)" if n else "0/0"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", help="also write the results here")
    args = ap.parse_args(argv)
    records = load()
    n_pairs = len({(r["smiles"], r["solvent"]) for r in records})
    print(f"{len(records)} computed spectra: {len(LABEL)} azo dyes, {n_pairs} dye-solvent pairs\n")

    print("1. Calibrate against experiment (per dye, solvent-averaged)")
    cal = calibrate(records)
    for row in cal:
        missing = "" if row["dyes"] == len(LABEL) else f"   ({len(LABEL) - row['dyes']} dye with no bright root)"
        print(
            f"   {row['geometry']:15s} {row['band']:24s} MAE {row['mae_nm']:6.1f} nm   bias {row['bias_nm']:+7.1f} nm"
            f"   Spearman {row['spearman']:+.2f}{missing}"
        )

    print("\n2. Use the measured floor, refuse an unmeasured one")
    calibrated = ExcitedStates(**CALIBRATED)
    floor = calibrated.systematic_floor("lambda_max_nm")
    assert floor is not None
    print(f"   {calibrated.method_tier()['id']}: floor {floor:g} nm")
    dyes = per_dye(records, "pbe-opt", BANDS["first bright (f >= 0.1)"])
    m = {d: Measurement(-c, 0.0, 1, (-c,), "nm") for d, (c, _) in dyes.items()}
    try:
        cut(m, keep=3, tier=ExcitedStates(preset="tda-b3lyp-svp", solvent="any"), quantity="lambda_max_nm")
    except UnmeasuredFloorError as e:
        print(f"   default settings: refused ({str(e).split(':')[0]})")

    print(f"\n3. Rank the {len(dyes)} dyes reddest-first, and check against experiment")
    results = {"calibration": cal, "floor_nm": floor, "rankings": []}
    for fl in (0.0, floor):
        r = ranking(dyes, fl)
        results["rankings"].append(r)
        label = "no floor" if fl == 0 else f"floor {fl:g} nm"
        print(f"   {label}: {len(r['groups'])} groups")
        print(f"      pairs it orders:        {pct(r['resolved_right'], r['resolved'])} in the measured order")
        if r["unresolved"]:
            n = pct(r["unresolved_right"], r["unresolved"])
            print(f"      pairs it refuses to order: {n} would have been right")
        if r["unranked_at_boundary"]:
            print("      keep 3 reddest: UNRANKED (the boundary falls inside a tie group)")
        else:
            print(f"      keep 3 reddest: {', '.join(r['survivors'])}")
    final = results["rankings"][-1]
    print(f"\n   tie groups at {floor:g} nm, reddest computed first (measured band in brackets):")
    for i, g in enumerate(final["groups"], 1):
        members = ", ".join(f"{d} [{dyes[d][1]:.0f}]" for d in sorted(g, key=lambda d: -dyes[d][0]))
        print(f"   {i}. {members}")
    if args.json:
        Path(args.json).write_text(json.dumps(results, indent=2, default=lambda x: None if math.isnan(x) else x))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
