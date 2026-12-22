"""How much the azo calibration depends on the rule that reads a band off a dye's roots.

    .venv/bin/python campaigns/azo_calib/band_rule.py

The runs read the FIRST root with f >= 0.1. This refits the same 27 reference dyes from their stored roots
(`roots.csv`: every root of both runs) with other thresholds and with the brightest root. No quantum chemistry is run.
It was written after the results were seen: it tests how fragile they are and does not replace the pre-registered rule.
"""

import csv
from collections import defaultdict
from pathlib import Path

from smeltery import excited_calibration as ec
from smeltery.excited import Spectrum, absorption_max

RULES = [("first", f) for f in (0.05, 0.08, 0.10, 0.12, 0.15, 0.20)] + [("brightest", 0.10)]
TARGET_NM = 520.0


def main() -> None:
    dyes: dict = defaultdict(lambda: {"e": [], "f": []})
    with open(Path(__file__).with_name("roots.csv"), newline="") as fh:
        for r in csv.DictReader(fh):
            d = dyes[r["method"], r["dye"]]
            d["class"], d["lab"] = r["class"], r["lab_nm"]
            d["e"].append(float(r["energy_eV"]))
            d["f"].append(float(r["f"]))
    print("method     rule       f>=   shift  floor  slope  class spread  offset from 520 nm")
    for method in ("b3lyp", "cam-b3lyp"):
        for rule, f_min in RULES:
            band = {n: read(d, rule, f_min) for (m, n), d in dyes.items() if m == method}
            refs = [
                ec.Reference(n, "", float(d["lab"]), d["class"])
                for (m, n), d in dyes.items()
                if m == method and d["class"] != "candidate"
            ]
            cal = ec.fit(refs, band, {"max_loo_spread_nm": 5.0, "min_references": 5})
            means = [c["mean_residual_nm"] for c in cal.classes.values() if c["checked"]]
            cands = [n for (m, n), d in dyes.items() if m == method and d["class"] == "candidate"]
            off = "  ".join(f"{n} {abs(band[n] + cal.shift_nm - TARGET_NM):.0f}" for n in cands)
            print(
                f"{method:10s} {rule:9s} {f_min:.2f}  {cal.shift_nm:+6.1f}  {cal.loo_mae_nm:5.1f}  {cal.slope:5.2f}"
                f"  {max(means) - min(means):12.1f}  {off}"
            )


def read(d: dict, rule: str, f_min: float) -> float:
    return absorption_max(Spectrum(tuple(d["e"]), tuple(d["f"])), window_nm=(250.0, 1000.0), f_bright=f_min, rule=rule)[
        0
    ]


if __name__ == "__main__":
    main()
