import json
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
cap = int(sys.argv[1])
EV = 1239.841984
rs = [json.loads(ln) for ln in open(HERE + "/data/calib2.jsonl")]
rs = [r for r in rs if r["heavy"] <= cap and "error" not in r]  # failed attempts are retried, not scored
by = {}
for r in rs:
    by.setdefault((r["smiles"], r["solvent"]), {})[r["geometry"]] = r
pairs = [k for k, v in by.items() if set(v) == {"mmff", "pbe-opt"}]


def rank(a):
    o = np.argsort(a)
    r = np.empty(len(a))
    r[o] = np.arange(len(a))
    return r


def pick(r, how):
    e = np.array(r["energies_eV"])
    f = np.array(r["f"])
    nm = EV / e
    if how == "S1":
        i = 0
    elif how == "first f>=0.1":
        j = np.where(f >= 0.1)[0]
        i = j[0] if len(j) else int(np.argmax(f))
    elif how == "brightest":
        i = int(np.argmax(f))
    elif how == "brightest <=700nm":
        m = nm <= 700
        i = int(np.argmax(np.where(m, f, -1)))
    return nm[i]


sizes = sorted({by[k]["mmff"]["heavy"] for k in pairs})
print(f"cap {cap}: {len(pairs)} complete pairs, {len({k[0] for k in pairs})} distinct dyes, heavy {sizes}")
for geom in ("mmff", "pbe-opt"):
    for how in ("S1", "first f>=0.1", "brightest", "brightest <=700nm"):
        c = np.array([pick(by[k][geom], how) for k in pairs])
        x = np.array([by[k][geom]["exp_nm"] for k in pairs])
        d = c - x
        rho = np.corrcoef(rank(c), rank(x))[0, 1] if len(c) > 2 else float("nan")
        rmse = np.sqrt((d**2).mean())
        print(
            f"{geom:8s} {how:18s} bias {d.mean():+7.1f}  MAE {np.abs(d).mean():6.1f}  "
            f"RMSE {rmse:6.1f}  max {np.abs(d).max():6.1f}  rho {rho:+.2f}"
        )
print("worst pairs (pbe-opt, first f>=0.1):")
rows = sorted(
    (
        (
            pick(by[k]["pbe-opt"], "first f>=0.1") - by[k]["pbe-opt"]["exp_nm"],
            by[k]["pbe-opt"]["exp_nm"],
            k[1],
            by[k]["pbe-opt"]["heavy"],
        )
        for k in pairs
    ),
    key=lambda t: -abs(t[0]),
)
for d, x, s, h in rows[:4]:
    print(f"  {d:+6.1f} nm  exp {x:.0f}  {s}  ({h} heavy)")
