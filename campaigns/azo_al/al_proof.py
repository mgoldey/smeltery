"""The confirmatory active-learning benchmark (protocol: PROOF.md in this folder).

    .venv/bin/python campaigns/azo_al/al_proof.py --stage confirm --out campaigns/azo_al/proof_confirm.json --jobs 4

Extends `al_retro.py` against the objections its write-up left open: random is a weak baseline (here also a one-shot
model and similarity search), the pool holds analogue families (here also a pool with one molecule per family), the
error oracle was independent between molecules (here it is correlated through chemistry), and one target in one
solvent was tested (here three targets in three solvents held out from development). `smeltery.al_proposers` is used
as shipped; `featurize` is memoised (a pure function), which changes no proposal.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import random
import statistics
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
from rdkit import Chem, DataStructs, RDLogger
from rdkit.Chem import rdFingerprintGenerator
from rdkit.Chem.Scaffolds import MurckoScaffold
from rdkit.ML.Cluster import Butina

from smeltery import al_proposers
from smeltery.al import ScoredCandidate
from smeltery.al_proposers import UncertaintyProposer, tanimoto_kernel

HERE = Path(__file__).resolve().parent
DATA = HERE / "data_raw" / "joung_rev03.csv"
MD5 = "565dbb010480d94e8bb41af1bfb75ea8"

STAGES = {
    # development: the solvent al_retro.py already looked at
    "develop": {"solvents": ["ClCCl"], "seeds": list(range(100, 110))},
    # confirmation: solvents and seeds nobody has run anything on
    "confirm": {"solvents": ["CC#N", "Cc1ccccc1", "CO"], "seeds": list(range(1000, 1020))},
}
TARGETS_NM = (450.0, 520.0, 600.0)
POOLS = ("full", "dedup")
ORACLES = ("exact", "correlated-error")
ARMS = ("random", "similarity", "passive", "greedy", "ei")
BASELINES = ("random", "similarity", "passive")  # the non-active arms the primary hypothesis is against
HIT_NM = 10.0
BATCH, ITERATIONS = 4, 15
BUDGET = BATCH * ITERATIONS
PASSIVE_RANDOM = 20  # the one-shot model's random training set, before it picks the remaining 40 at once
SIM_TOP = 3  # similarity search expands around the 3 best-scored molecules
DEDUP_SIMILARITY = 0.6  # Butina clusters at Tanimoto >= 0.6 on Morgan-2 bits; one molecule per cluster
ERROR_SD_NM = 31.0 * (math.pi / 2) ** 0.5  # mean |error| = the tier's 31 nm floor
ERROR_RHO = 0.7  # the share of the error variance that is shared through chemistry (Tanimoto kernel)
ALPHA = 0.05


# ---- data ---------------------------------------------------------------------------------------------------------


def load_pool(solvent: str) -> dict[str, float]:
    """Canonical SMILES -> mean measured lambda_max (nm) in `solvent`."""
    digest = hashlib.md5(DATA.read_bytes()).hexdigest()  # noqa: S324 - matching figshare's published checksum
    if digest != MD5:
        raise SystemExit(f"{DATA}: MD5 {digest}, expected {MD5} (figshare 12045567 v3)")
    RDLogger.DisableLog("rdApp.*")
    reports: dict[str, list[float]] = defaultdict(list)
    with DATA.open() as fh:
        for row in csv.DictReader(fh):
            if row["Solvent"] != solvent or not row["Absorption max (nm)"]:
                continue
            mol = Chem.MolFromSmiles(row["Chromophore"])
            if mol is not None:
                reports[Chem.MolToSmiles(mol)].append(float(row["Absorption max (nm)"]))
    return {s: statistics.fmean(v) for s, v in reports.items()}


def dedup(smiles: list[str]) -> list[str]:
    """One molecule per Butina cluster (the cluster's centroid), in the input order."""
    gen = rdFingerprintGenerator.GetMorganGenerator(radius=2, fpSize=2048)
    fps = [gen.GetFingerprint(Chem.MolFromSmiles(s)) for s in smiles]
    dists = []
    for i in range(1, len(fps)):
        dists.extend(1.0 - x for x in DataStructs.BulkTanimotoSimilarity(fps[i], fps[:i]))
    keep = {c[0] for c in Butina.ClusterData(dists, len(fps), 1.0 - DEDUP_SIMILARITY, isDistData=True)}
    return [s for i, s in enumerate(smiles) if i in keep]


def scaffold(smiles: str) -> str:
    return MurckoScaffold.MurckoScaffoldSmiles(smiles=smiles)


# ---- the shipped featurizer, memoised -------------------------------------------------------------------------------

_FEATURES: dict[str, np.ndarray] = {}
_shipped_featurize = al_proposers.featurize


def _memo_featurize(smiles):
    smiles = list(smiles)
    missing = [s for s in dict.fromkeys(smiles) if s not in _FEATURES]
    if missing:
        for s, row in zip(missing, _shipped_featurize(missing), strict=True):
            _FEATURES[s] = row
    if not smiles:
        return _shipped_featurize([])
    return np.vstack([_FEATURES[s] for s in smiles])


al_proposers.featurize = _memo_featurize


# ---- the oracle ---------------------------------------------------------------------------------------------------


_CHOL: dict[tuple, np.ndarray] = {}


def _pool_cholesky(smiles: tuple[str, ...]) -> np.ndarray:
    """The Cholesky factor of the pool's Tanimoto kernel, built 8 rows at a time (the shipped kernel's own 64-row
    blocks take over a gigabyte against a whole pool) and kept per pool: the targets of a solvent share it."""
    if smiles not in _CHOL:
        x = _memo_featurize(smiles)
        k = np.vstack([tanimoto_kernel(x[i : i + 8], x) for i in range(0, len(x), 8)])
        _CHOL.clear()  # one pool at a time per worker: jobs come task by task
        _CHOL[smiles] = np.linalg.cholesky(k + 1e-6 * np.eye(len(smiles)))
    return _CHOL[smiles]


def oracle_error(smiles: list[str], seed: int, oracle: str) -> dict[str, float]:
    """The scoring error, drawn once per (task, seed) and shared by every arm: none, or a Gaussian field whose
    covariance is ERROR_RHO of the Tanimoto kernel plus independent noise, total sd ERROR_SD_NM."""
    if oracle == "exact":
        return dict.fromkeys(smiles, 0.0)
    chol = _pool_cholesky(tuple(smiles))
    rng = np.random.default_rng(20_000 + seed)
    shared = chol @ rng.standard_normal(len(smiles))
    own = rng.standard_normal(len(smiles))
    e = ERROR_SD_NM * (math.sqrt(ERROR_RHO) * shared + math.sqrt(1.0 - ERROR_RHO) * own)
    return dict(zip(smiles, e.tolist(), strict=True))


# ---- the arms -----------------------------------------------------------------------------------------------------


def _similarity_pick(pool: list[str], history: list[ScoredCandidate], n: int) -> list[str]:
    seen = {c.smiles for c in history}
    cands = [s for s in pool if s not in seen]
    best = [c.smiles for c in sorted(history, key=lambda c: c.score)[:SIM_TOP]]
    sim = tanimoto_kernel(_memo_featurize(cands), _memo_featurize(best)).max(axis=1)
    order = sorted(range(len(cands)), key=lambda i: (-sim[i], i))
    return [cands[i] for i in order[:n]]


def run_one(task: dict, seed: int, arm: str, oracle: str, error: dict[str, float]) -> dict:
    pool, values, target = task["pool"], task["values"], task["target"]
    history: list[ScoredCandidate] = []
    shipped = {
        "random": UncertaintyProposer(pool, seed=seed, acquisition="random"),
        "greedy": UncertaintyProposer(pool, seed=seed, acquisition="lcb", kappa=0.0),
        "ei": UncertaintyProposer(pool, seed=seed, acquisition="ei"),
    }
    cold = shipped["random"]  # every arm's first batch is this draw, so the arms are paired

    def score(s: str, it: int) -> None:
        seen = abs(values[s] + error[s] - target)
        history.append(ScoredCandidate(s, f"m{len(history)}", seen, None, 1, it))

    it = 0
    while len(history) < BUDGET:
        n = min(BATCH, BUDGET - len(history))
        if len(history) < BATCH or arm == "random":
            picks = cold.propose(history, n)
        elif arm == "passive":
            if len(history) < PASSIVE_RANDOM:
                picks = cold.propose(history, n)
            else:  # one shot: the model trained on the random set picks everything that is left
                picks = shipped["greedy"].propose(history, BUDGET - len(history))
        elif arm == "similarity":
            picks = _similarity_pick(pool, history, n)
        else:
            picks = shipped[arm].propose(history, n)
        for s in picks:
            score(s, it)
        it += 1
    true = [abs(values[c.smiles] - target) for c in history]
    hits = [c.smiles for c, t in zip(history, true, strict=True) if t <= HIT_NM]
    return {
        "solvent": task["solvent"],
        "target": target,
        "pool": task["pool_kind"],
        "oracle": oracle,
        "arm": arm,
        "seed": seed,
        "hits": len(hits),
        "hit_scaffolds": len({scaffold(s) for s in hits}),
        "best_nm": min(true),
        "first_hit": next((i + 1 for i, t in enumerate(true) if t <= HIT_NM), None),
        "picks": [c.smiles for c in history],
    }


# ---- running ------------------------------------------------------------------------------------------------------

_TASKS: dict = {}


def _init(tasks):
    global _TASKS
    _TASKS = tasks


def _job(args):
    key, seed, oracle = args
    task = _TASKS[key]
    error = oracle_error(task["pool"], seed, oracle)
    return [run_one(task, seed, arm, oracle, error) for arm in ARMS]


def build_tasks(solvents: list[str]) -> dict:
    tasks = {}
    for solvent in solvents:
        values = load_pool(solvent)
        full = sorted(values)
        pools = {"full": full, "dedup": dedup(full)}
        for kind, pool in pools.items():
            for target in TARGETS_NM:
                tasks[(solvent, kind, target)] = {
                    "solvent": solvent,
                    "pool_kind": kind,
                    "target": target,
                    "pool": pool,
                    "values": {s: values[s] for s in pool},
                    "pool_hits": sum(abs(values[s] - target) <= HIT_NM for s in pool),
                }
    return tasks


# ---- statistics ---------------------------------------------------------------------------------------------------


def paired_bootstrap(diffs: dict, n: int = 10_000, seed: int = 0) -> list[float]:
    """Means of the paired differences over tasks, resampling seeds within each task (stratified)."""
    r = random.Random(seed)
    strata = list(diffs.values())
    total = sum(len(d) for d in strata)
    return sorted(sum(sum(r.choices(d, k=len(d))) for d in strata) / total for _ in range(n))


def holm(pvalues: dict[str, float]) -> dict[str, bool]:
    order = sorted(pvalues, key=pvalues.get)
    out, still = {}, True
    for i, name in enumerate(order):
        still = still and pvalues[name] <= ALPHA / (len(order) - i)
        out[name] = still
    return out


def compare(runs: list[dict], pool: str, oracle: str, arm: str, base: str) -> dict:
    by = {(r["solvent"], r["target"], r["pool"], r["oracle"], r["arm"], r["seed"]): r for r in runs}
    diffs: dict = defaultdict(list)
    wins_by_task: dict = {}
    for (sv, t, p, o, a, s), r in by.items():
        if p == pool and o == oracle and a == arm:
            diffs[(sv, t)].append(r["hits"] - by[(sv, t, p, o, base, s)]["hits"])
    for task, d in diffs.items():
        wins_by_task[f"{task[0]} {task[1]:g}"] = statistics.fmean(d)
    boot = paired_bootstrap(diffs)
    mean = sum(sum(d) for d in diffs.values()) / sum(len(d) for d in diffs.values())
    p_one_sided = (sum(b <= 0 for b in boot) + 1) / (len(boot) + 1)
    return {
        "mean": mean,
        "ci95": [boot[int(0.025 * len(boot))], boot[int(0.975 * len(boot)) - 1]],
        "p_one_sided": p_one_sided,
        "tasks_ahead": sum(v > 0 for v in wins_by_task.values()),
        "tasks": wins_by_task,
    }


def summarise(runs: list[dict], tasks: dict) -> dict:
    out: dict = {
        "tasks": {
            f"{k[0]} {k[1]} {k[2]:g}": {"pool": len(t["pool"]), "pool_hits": t["pool_hits"]} for k, t in tasks.items()
        },
        "settings": {},
    }
    for pool in POOLS:
        for oracle in ORACLES:
            rs = [r for r in runs if r["pool"] == pool and r["oracle"] == oracle]
            setting: dict = {
                "arms": {
                    a: {
                        "mean_hits": statistics.fmean(r["hits"] for r in rs if r["arm"] == a),
                        "mean_hit_scaffolds": statistics.fmean(r["hit_scaffolds"] for r in rs if r["arm"] == a),
                    }
                    for a in ARMS
                },
                "ei_minus": {b: compare(runs, pool, oracle, "ei", b) for b in (*BASELINES, "greedy")},
            }
            out["settings"][f"{pool} / {oracle}"] = setting
    primary = out["settings"]["dedup / correlated-error"]["ei_minus"]
    verdict = holm({b: primary[b]["p_one_sided"] for b in BASELINES})
    out["primary"] = {"holm_reject_at_0.05": verdict, "all_three": all(verdict.values())}
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--stage", choices=sorted(STAGES), required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--seeds", type=int, default=None, help="only the first N seeds of the stage (smoke runs)")
    a = ap.parse_args(argv)
    stage = STAGES[a.stage]
    seeds = stage["seeds"][: a.seeds] if a.seeds else stage["seeds"]
    tasks = build_tasks(stage["solvents"])
    jobs = [(k, s, o) for k in tasks for o in ORACLES for s in seeds]
    with ProcessPoolExecutor(a.jobs, initializer=_init, initargs=(tasks,)) as ex:
        runs = [r for batch in ex.map(_job, jobs, chunksize=len(seeds)) for r in batch]
    summary = summarise(runs, tasks)
    doc = {"stage": a.stage, "seeds": seeds, "summary": summary, "runs": runs}
    a.out.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n")
    print(json.dumps({k: summary[k] for k in ("primary",)}, indent=1))
    for name, s in summary["settings"].items():
        print(name, {a: round(v["mean_hits"], 2) for a, v in s["arms"].items()})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
