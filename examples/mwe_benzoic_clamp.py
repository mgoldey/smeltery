"""Minimum working funnel: a para-substituted series in a bidentate, arginine-like clamp.

Run (about a minute on one core at the defaults):

    OPENBLAS_NUM_THREADS=1 uv run python examples/mwe_benzoic_clamp.py
    OPENBLAS_NUM_THREADS=1 uv run python examples/mwe_benzoic_clamp.py --tiers mmff,xtb,ferric

What it adds to `examples/mwe_benzoic.py`, which it does not replace:

1.  **The clamp is a geometry a protein could hold.** `mwe_benzoic.py` puts +1 beyond each carboxyl
    oxygen along its own C-O bond. Those bonds splay, so the two charges end up about 7.5 A apart --
    wider than the carboxylate itself -- and they total +2. A guanidinium's two N-eta atoms are
    2.3 A apart and carry one unit of charge between them. `clamp_from` builds that pair instead,
    in the carboxylate plane, each charge 2.85 A from its oxygen. `--compare-placement` prints both.

2.  **More than one tier.** The funnel runs a gate before the ranker, which is what the tier
    protocol is for: MMFF94 strain, optionally GFN2-xTB in the field, then the ferric SCFs whose
    difference is the only quantity ranked. Pick them with `--tiers`.

3.  **A series wide enough to check.** Six para substituents spanning Hammett sigma_p, so the
    ranking can be held against a published ordering rather than only against itself.

What it is not: a binding affinity, or a validation. Point charges are not a protein, dE_int is an
interaction energy and not a free energy, and nothing here was fitted to the sigma_p column -- it is
printed so a wrong ordering is visible, not to claim agreement. See `docs/worked-example.md`.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import numpy as np

from smeltery import Candidate, PointCharge, RunRecord, cut, paired_delta, unpaired_delta
from smeltery.tiers import FieldDftInteraction, ForceField, Gfn2, PairedPoses

#: Para-substituted benzoic acids and their Hammett sigma_p (Hansch, Leo and Taft, Chem. Rev. 91,
#: 165 (1991), Table 1). sigma_p is a substituent constant, not a prediction of dE_int: it is here
#: as an external ordering to notice disagreement with.
SERIES: dict[str, tuple[str, float]] = {
    "benzoic": ("OC(=O)c1ccccc1", 0.00),
    "4-NH2": ("OC(=O)c1ccc(N)cc1", -0.66),
    "4-OMe": ("OC(=O)c1ccc(OC)cc1", -0.27),
    "4-F": ("OC(=O)c1ccc(F)cc1", 0.06),
    "4-Cl": ("OC(=O)c1ccc(Cl)cc1", 0.23),
    "4-NO2": ("OC(=O)c1ccc([N+](=O)[O-])cc1", 0.78),
}

#: Geometry of a bidentate guanidinium-carboxylate salt bridge. N-eta separation is 2 x 1.33 A x
#: sin(60 deg) from the guanidinium's own N-C-N angle; 2.85 A is the N...O distance of a short
#: charged N-H...O hydrogen bond. One unit of charge, split between the two donor nitrogens: an
#: idealization of a delocalized guanidinium, not a force field's charges.
N_ETA_SEPARATION_ANG = 2.30
N_TO_O_ANG = 2.85
CLAMP_TOTAL_CHARGE = 1.0


def _carboxyl(pose) -> tuple[int, int, int]:
    """Indices (carboxyl carbon, oxygen, oxygen) of the -COOH group."""
    sym, xyz = pose.symbols, pose.coords_ang
    o_idx = [i for i, s in enumerate(sym) if s == "O"]
    c_idx = next(
        i for i, s in enumerate(sym) if s == "C" and sum(np.linalg.norm(xyz[i] - xyz[o]) < 1.5 for o in o_idx) == 2
    )
    near = sorted(o_idx, key=lambda o: np.linalg.norm(xyz[o] - xyz[c_idx]))[:2]
    return c_idx, near[0], near[1]


def clamp_from(parent: Candidate) -> list[PointCharge]:
    """A bidentate pair of charges on the parent's pose 0, in the carboxylate plane.

    Both charges sit `N_TO_O_ANG` from their own oxygen and `N_ETA_SEPARATION_ANG` from each other,
    which is where an arginine's two N-eta atoms sit in a salt bridge. They share one unit of charge.
    """
    pose = parent.poses[0]
    xyz = pose.coords_ang
    c_idx, o1, o2 = _carboxyl(pose)

    axis = (xyz[o1] + xyz[o2]) / 2.0 - xyz[c_idx]
    axis /= np.linalg.norm(axis)
    lateral = xyz[o1] - xyz[o2]
    half_oo = np.linalg.norm(lateral) / 2.0
    lateral = lateral / np.linalg.norm(lateral)

    half_nn = N_ETA_SEPARATION_ANG / 2.0
    offset = half_nn - half_oo  # how far a donor sits outside its oxygen, across the axis
    along = N_TO_O_ANG**2 - offset**2
    if along <= 0:  # pragma: no cover - only if the constants are edited into nonsense
        raise ValueError(f"no bidentate geometry with N...O {N_TO_O_ANG} A and N-eta gap {N_ETA_SEPARATION_ANG} A")
    # Both oxygens sit at the same distance along the axis in a symmetric carboxylate; use the mean
    # so the clamp is symmetric even when the pose is not exactly so.
    o_along = float(np.mean([np.dot(xyz[o] - xyz[c_idx], axis) for o in (o1, o2)]))
    tip = xyz[c_idx] + (o_along + np.sqrt(along)) * axis

    q = CLAMP_TOTAL_CHARGE / 2.0
    return [PointCharge(q, tuple(float(v) for v in tip + s * half_nn * lateral)) for s in (+1.0, -1.0)]


def bond_extended_clamp(parent: Candidate, distance: float = 3.0, q: float = 1.0) -> list[PointCharge]:
    """The placement `examples/mwe_benzoic.py` uses: q beyond each oxygen along its own C-O bond."""
    pose = parent.poses[0]
    xyz = pose.coords_ang
    c_idx, o1, o2 = _carboxyl(pose)
    out = []
    for o in (o1, o2):
        u = xyz[o] - xyz[c_idx]
        out.append(PointCharge(q, tuple(float(v) for v in xyz[o] + distance * u / np.linalg.norm(u))))
    return out


def describe_placement(parent: Candidate) -> str:
    """Both placements measured on the same pose, so the difference is visible rather than asserted."""
    pose = parent.poses[0]
    xyz = pose.coords_ang
    _, o1, o2 = _carboxyl(pose)
    lines = [f"carboxylate O...O {np.linalg.norm(xyz[o1] - xyz[o2]):.2f} A"]
    placements = (("bond-extended (mwe_benzoic.py)", bond_extended_clamp(parent)), ("bidentate", clamp_from(parent)))
    for label, field in placements:
        pts = np.array([c.xyz_ang for c in field])
        gap = float(np.linalg.norm(pts[0] - pts[1]))
        near = [min(float(np.linalg.norm(p - xyz[o])) for o in (o1, o2)) for p in pts]
        total = sum(c.q for c in field)
        lines.append(
            f"{label:32} total {total:+.1f} e, charges {gap:5.2f} A apart, nearest O {near[0]:.2f} and {near[1]:.2f} A"
        )
    return "\n".join(lines)


def build_tiers(names: list[str], basis: str, functional: str) -> list:
    tiers: list = []
    for n in names:
        if n == "mmff":
            tiers.append(ForceField())
        elif n == "xtb":
            tiers.append(Gfn2())
        elif n == "ferric":
            # check_memory=False is REQUIRED for any basis but sto-3g: the tier's cost and memory
            # model counts basis functions from an STO-3G table and raises on anything else.
            tiers.append(FieldDftInteraction(functional=functional, basis=basis, check_memory=basis == "sto-3g"))
        else:
            raise SystemExit(f"unknown tier {n!r}: pick from mmff, xtb, ferric")
    if not any(isinstance(t, FieldDftInteraction) for t in tiers):
        raise SystemExit("the ferric tier is the only one that ranks: keep 'ferric' in --tiers")
    return tiers


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tiers", default="mmff,ferric", help="comma-separated: mmff, xtb, ferric (default mmff,ferric)")
    ap.add_argument("--basis", default="sto-3g", help="orbital basis (def2-svp is the accuracy variant)")
    ap.add_argument("--functional", default="PBE")
    ap.add_argument("--n-poses", type=int, default=4)
    ap.add_argument("--keep", type=int, default=2, help="how many the cut keeps")
    ap.add_argument("--out-dir", type=Path, default=Path("out"))
    ap.add_argument("--compare-placement", action="store_true", help="measure both clamps and stop")
    args = ap.parse_args(argv)

    cands = [Candidate(n, s) for n, (s, _) in SERIES.items()]
    parent = cands[0]

    poses = PairedPoses(n_poses=args.n_poses)
    poses.run(cands, {"parent": parent})

    if args.compare_placement:
        print(describe_placement(parent))
        return 0

    field = clamp_from(parent)
    tiers = build_tiers(args.tiers.split(","), args.basis, args.functional)

    timings: dict[str, float] = {}
    for tier in tiers:
        t0 = time.perf_counter()
        tier.run(cands, {"field": field})
        timings[tier.name] = time.perf_counter() - t0

    paired = {c.name: paired_delta(parent, c, "dE_int") for c in cands}
    unpaired = {c.name: unpaired_delta(parent, c, "dE_int") for c in cands[1:]}

    print(describe_placement(parent), "\n")
    print(f"{'candidate':10} {'formula':12} {'sigma_p':>8} {'paired ddE (kcal/mol)':>26} {'unpaired SEM':>13}")
    for c in sorted(cands, key=lambda c: paired[c.name].mean):
        m = paired[c.name]
        u = f"{unpaired[c.name].sem:.4f}" if c.name in unpaired else "-"
        print(f"{c.name:10} {c.formula:12} {SERIES[c.name][1]:+8.2f} {m.mean:+12.4f} +/- {m.sem:7.4f} {u:>13}")

    res = cut({k: v for k, v in paired.items() if k != parent.name}, keep=args.keep, z=2.0)
    print(
        f"\ncut (keep={args.keep}, z=2):",
        "UNRANKED at the boundary" if res.unranked_at_boundary else f"survivors={res.survivors}",
        "| groups:",
        res.groups,
        *res.notes,
    )
    print("tier wall time:", ", ".join(f"{k} {v:.1f} s" for k, v in timings.items()))

    rec = RunRecord(
        campaign="mwe-benzoic-clamp",
        inputs={
            "candidates": {n: s for n, (s, _) in SERIES.items()},
            "hammett_sigma_p": {n: sp for n, (_, sp) in SERIES.items()},
            "field": [(c.q, c.xyz_ang) for c in field],
            "field_model": {
                "shape": "bidentate guanidinium-like pair",
                "n_eta_separation_ang": N_ETA_SEPARATION_ANG,
                "n_to_o_ang": N_TO_O_ANG,
                "total_charge_e": CLAMP_TOTAL_CHARGE,
            },
            "parent": parent.name,
        },
        tiers=[{"name": t.name, **t.settings()} for t in (poses, *tiers)],
        results={
            "paired_ddE": {
                k: {"mean": v.mean, "sem": v.sem, "n": v.n, "per_pose": v.per_pose} for k, v in paired.items()
            },
            "unpaired_sem": {k: v.sem for k, v in unpaired.items()},
            "cut": {"groups": res.groups, "survivors": res.survivors, "unranked": res.unranked_at_boundary},
            "tier_seconds": timings,
        },
    )
    args.out_dir.mkdir(exist_ok=True)
    path = args.out_dir / f"run-{rec.input_digest[:12]}.json"
    path.write_text(rec.to_json())
    fer = rec.ferric
    print(f"run record: {path}  (ferric {fer['version']} @ {fer['commit'] or fer['source']}: {fer['provenance']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
