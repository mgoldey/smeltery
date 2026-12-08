"""Compare the GP proposer with random selection on a SYNTHETIC labelled series, and record both evaluations.

The labels are made up: an absorption-maximum-like value built from substituent contributions plus a donor-acceptor
synergy, with Gaussian noise. They are additive by construction, which a fingerprint GP can learn, so a win here shows
that the harness works and that the GP can learn a real signal. It is NOT evidence about measured spectra.

    python examples/surrogate_replay_synthetic.py OUT_DIR

writes content-addressed records under OUT_DIR (`smeltery.propose.runrecord`) and prints the comparison.
"""

from __future__ import annotations

import random
import sys
from pathlib import Path

from rdkit import Chem

from smeltery.al import PoolProposer, ScoredCandidate
from smeltery.generate.substitutional import substituent_scan
from smeltery.propose import GaussianProcess, GPProposer
from smeltery.propose import runrecord as rr

PARENT = "c1ccc(cc1)/N=N/c1ccc(cc1)"
SUBSTITUENTS = {
    "F": "F",
    "Cl": "Cl",
    "Me": "C",
    "OMe": "OC",
    "NH2": "N",
    "OH": "O",
    "CN": "C#N",
    "CF3": "C(F)(F)F",
    "NO2": "[N+](=O)[O-]",
    "NMe2": "N(C)C",
}
# the SMARTS that count each substituent on a ring, and what each contributes (nm)
EFFECT = {
    "NMe2": ("[NX3;H0](C)(C)c", 40.0),
    "OMe": ("[OX2]([CH3])c", 15.0),
    "NH2": ("[NX3;H2]c", 22.0),
    "OH": ("[OX2H]c", 10.0),
    "NO2": ("[N+](=O)[O-]", 35.0),
    "CN": ("C#N", 15.0),
    "CF3": ("C(F)(F)F", 6.0),
    "F": ("Fc", -3.0),
    "Cl": ("Clc", -2.0),
    "Me": ("[CH3]c", 3.0),
}
DONORS, ACCEPTORS = ("NMe2", "NH2", "OMe", "OH"), ("NO2", "CN")
NOISE_NM = 3.0


def pool() -> list[str]:
    """Singly and doubly substituted E-azobenzenes: enough molecules that buying 30 of them is not buying them all."""
    singles = [i.canonical for i in substituent_scan(PARENT, SUBSTITUENTS, site_smarts="[cH:1]")]
    found = set(singles)
    for smi in singles:
        found.update(i.canonical for i in substituent_scan(smi, SUBSTITUENTS, site_smarts="[cH:1]"))
    return sorted(s for s in found if "/N=N/" in s)


def synthetic_lambda_max(smiles: str, rng: random.Random) -> float:
    mol = Chem.MolFromSmiles(smiles)
    counts = {k: len(mol.GetSubstructMatches(Chem.MolFromSmarts(patt))) for k, (patt, _) in EFFECT.items()}
    value = 300.0 + sum(EFFECT[k][1] * min(counts[k], 2) for k in EFFECT)
    if any(counts[d] for d in DONORS) and any(counts[a] for a in ACCEPTORS):
        value += 30.0  # push-pull synergy
    return value + rng.gauss(0.0, NOISE_NM)


def main(out_dir: str, n_seeds: int = 10) -> int:
    rng = random.Random(0)
    labels = {s: (synthetic_lambda_max(s, rng), NOISE_NM) for s in pool()}
    seeds = list(range(n_seeds))
    factories = {
        "gp": lambda seed: GPProposer(parent_smiles=PARENT, candidates=list(labels), maximize=True, seed=seed),
        "random": lambda seed: PoolProposer(list(labels), seed=seed),
    }
    records, _ = rr.record_replay(
        out_dir,
        labels,
        factories,
        parent_smiles=PARENT,
        seeds=seeds,
        n_initial=6,
        iterations=6,
        batch=4,
        maximize=True,
        extra_data={"synthetic": True},
    )
    history = [
        ScoredCandidate(smiles=s, name=s, score=v, uncertainty=u, n_poses=3, iteration=0)
        for s, (v, u) in random.Random(1).sample(sorted(labels.items()), 50)
    ]
    cv, _ = rr.record_cv(
        out_dir,
        history,
        lambda: GaussianProcess(noise_floor=NOISE_NM),
        parent_smiles=PARENT,
        k=5,
        extra_data={"synthetic": True},
    )
    print(f"{len(labels)} molecules; best label {max(v for v, _ in labels.values()):.1f} nm")
    print("replay (6 initial + 4 per iteration x 6, mean regret in nm over seeds; 0 = found the best):")
    for rec in records:
        m = rec["metrics"]
        curve = " ".join(f"{x:5.1f}" for x in m["mean_regret_curve"])
        print(
            f"  {rec['subject']['ref']:7s} regret by iteration: {curve}   "
            f"reached the best in {m['n_reached_best']}/{m['n_seeds']} seeds"
        )
    keys = ("mae", "spearman", "nll", "coverage_68", "coverage_95", "z_rms")
    print("5-fold CV of the GP on 50 labelled points: " + ", ".join(f"{k} {cv['metrics'][k]:.2f}" for k in keys))
    print(f"records in {out_dir}: {len(rr.read_records(out_dir))}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    sys.exit(main(str(Path(sys.argv[1]))))
