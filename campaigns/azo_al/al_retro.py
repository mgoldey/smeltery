"""Retrospective active learning on measured absorption maxima (protocol: README.md in this folder).

    .venv/bin/python campaigns/azo_al/al_retro.py --out campaigns/azo_al/results.json [--seeds 30] [--jobs 2]

Drives `smeltery.al_proposers.UncertaintyProposer` as shipped, with measured lambda_max as the oracle, and compares
expected improvement and LCB against the proposer's own random baseline, paired by seed.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import random
import statistics
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
from rdkit import Chem, RDLogger

from smeltery.al import ScoredCandidate
from smeltery.al_proposers import UncertaintyProposer

HERE = Path(__file__).resolve().parent
DATA = HERE / "data_raw" / "joung_rev03.csv"
MD5 = "565dbb010480d94e8bb41af1bfb75ea8"
SOLVENT = "ClCCl"  # dichloromethane, as the database writes it
TARGET_NM = 520.0
HIT_NM = 10.0
BATCH, ITERATIONS = 4, 15
ARMS = ("random", "ei", "lcb")
ORACLES = ("exact", "calibrated-error")
ERROR_SD_NM = 31.0 * (np.pi / 2) ** 0.5  # an N(0, sd) whose mean absolute value is the tier's 31 nm floor


def load_pool() -> dict[str, float]:
    """Canonical SMILES -> mean measured lambda_max (nm) in dichloromethane."""
    digest = hashlib.md5(DATA.read_bytes()).hexdigest()  # noqa: S324 - matching figshare's published checksum
    if digest != MD5:
        raise SystemExit(f"{DATA}: MD5 {digest}, expected {MD5} (figshare 12045567 v3)")
    RDLogger.DisableLog("rdApp.*")
    reports: dict[str, list[float]] = defaultdict(list)
    with DATA.open() as fh:
        for row in csv.DictReader(fh):
            if row["Solvent"] != SOLVENT or not row["Absorption max (nm)"]:
                continue
            mol = Chem.MolFromSmiles(row["Chromophore"])
            if mol is not None:
                reports[Chem.MolToSmiles(mol)].append(float(row["Absorption max (nm)"]))
    return {s: statistics.fmean(v) for s, v in reports.items()}


def run_one(pool: dict[str, float], seed: int, arm: str, oracle: str) -> dict:
    smiles = list(pool)
    rng = np.random.default_rng(10_000 + seed)  # the oracle's error: one draw per molecule per seed, shared by arms
    error = dict(zip(smiles, rng.normal(0.0, ERROR_SD_NM, len(smiles)), strict=True))
    proposer = UncertaintyProposer(smiles, seed=seed, acquisition=arm)
    history: list[ScoredCandidate] = []
    hits, first_hit, best = 0, None, float("inf")
    for it in range(ITERATIONS):
        for s in proposer.propose(history, BATCH):
            true_off = abs(pool[s] - TARGET_NM)
            seen = pool[s] + (error[s] if oracle == "calibrated-error" else 0.0)
            history.append(ScoredCandidate(s, f"m{len(history)}", abs(seen - TARGET_NM), None, 1, it))
            best = min(best, true_off)
            if true_off <= HIT_NM:
                hits += 1
                first_hit = first_hit or len(history)
    return {"seed": seed, "arm": arm, "oracle": oracle, "hits": hits, "first_hit": first_hit, "best_nm": best,
            "evaluations": len(history)}  # fmt: skip


def _job(args):
    return run_one(*args)


def bootstrap(diffs: list[float], n: int = 10_000, seed: int = 0) -> tuple[float, float]:
    r = random.Random(seed)
    means = sorted(statistics.fmean(r.choices(diffs, k=len(diffs))) for _ in range(n))
    return means[int(0.025 * n)], means[int(0.975 * n) - 1]


def summarise(runs: list[dict], pool: dict[str, float]) -> dict:
    n_hits = sum(abs(v - TARGET_NM) <= HIT_NM for v in pool.values())
    out = {
        "pool": len(pool),
        "pool_hits": n_hits,
        "random_expectation": BATCH * ITERATIONS * n_hits / len(pool),
        "oracles": {},
    }
    by = {(r["oracle"], r["arm"], r["seed"]): r for r in runs}
    seeds = sorted({r["seed"] for r in runs})
    for oracle in ORACLES:
        o: dict = {}
        for arm in ARMS:
            rs = [by[(oracle, arm, s)] for s in seeds]
            o[arm] = {
                "mean_hits": statistics.fmean(r["hits"] for r in rs),
                "mean_best_nm": statistics.fmean(r["best_nm"] for r in rs),
                "median_first_hit": statistics.median(r["first_hit"] or BATCH * ITERATIONS + 1 for r in rs),
                "seeds_with_no_hit": sum(r["first_hit"] is None for r in rs),
            }
        for arm in ("ei", "lcb"):
            diffs = [by[(oracle, arm, s)]["hits"] - by[(oracle, "random", s)]["hits"] for s in seeds]
            lo, hi = bootstrap(diffs)
            o[f"{arm}_minus_random"] = {"mean": statistics.fmean(diffs), "ci95": [lo, hi], "wins": lo > 0}
        out["oracles"][oracle] = o
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seeds", type=int, default=30)
    ap.add_argument("--jobs", type=int, default=2)
    a = ap.parse_args(argv)
    pool = load_pool()
    jobs = [(pool, s, arm, o) for o in ORACLES for arm in ARMS for s in range(a.seeds)]
    with ProcessPoolExecutor(a.jobs) as ex:
        runs = list(ex.map(_job, jobs))
    summary = summarise(runs, pool)
    a.out.write_text(json.dumps({"summary": summary, "runs": runs}, indent=1, sort_keys=True) + "\n")
    print(json.dumps(summary, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
