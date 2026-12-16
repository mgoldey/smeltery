"""Resumable TDA-B3LYP/def2-SVP + PCM calibration of the azo-dye excited-state tier.

For each (dye, solvent) pair in data/azo_pairs.json (Joung et al. experimental
absorption maxima, azo subset) it computes the TDDFT spectrum in the solvent on
two geometries: the tier's own MMFF conformer ("mmff") and a PBE/def2-SVP
vacuum optimization of it ("pbe-opt"). One JSON record per (pair, geometry) is
appended to data/calib2.jsonl; a record already there is skipped, so the script
can be stopped and restarted at any time (the optimized geometries are cached
in data/geoms/). Usage:

    python calib_run.py --max-heavy 28            # run / resume
    python calib_run.py --max-heavy 28 --dry-run  # list what is left, run nothing
    python calib_run.py --check                   # re-run one finished pair and compare
"""

import argparse
import hashlib
import json
import os
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
OUT = os.path.join(DATA, "calib2.jsonl")
GEOMS = os.path.join(DATA, "geoms")
PAIRS = os.path.join(DATA, "azo_pairs.json")
PRESET = "tda-b3lyp-svp"


def key(smi):
    return hashlib.sha1(smi.encode()).hexdigest()[:12]


def load_done():
    done = set()
    if os.path.exists(OUT):
        for line in open(OUT):
            r = json.loads(line)
            done.add((r["smiles"], r["solvent"], r["geometry"], "error" in r))
    return {(s, v, g) for s, v, g, err in done if not err}


def parse_xyz(path, Pose):
    lines = open(path).read().strip().splitlines()[2:]
    return Pose(
        tuple(ln.split()[0] for ln in lines),
        np.array([[float(x) for x in ln.split()[1:4]] for ln in lines]),
    )


def optimized(smi, ferric, excited, Pose):
    os.makedirs(GEOMS, exist_ok=True)
    f = os.path.join(GEOMS, key(smi) + ".xyz")
    if os.path.exists(f):
        return parse_xyz(f, Pose), None
    p0 = excited.conformers(smi, 1, 7)[0]
    mol = ferric.Molecule.from_xyz_string(p0.to_xyz("x"), charge=excited._net_charge(smi))
    t0 = time.time()
    r = ferric.run_optimize(mol, "def2-svp", max_steps=150, e_conv=1e-5, method="scf", xc="pbe")
    if not r.converged:
        raise RuntimeError("geometry optimization did not converge")
    open(f, "w").write(r.mol().to_xyz_string())
    return parse_xyz(f, Pose), round(time.time() - t0)


def spectrum(smi, sol, pose, ExcitedStates, Candidate):
    c = Candidate(name="x", smiles=smi)
    c.poses = [pose]
    t = ExcitedStates(preset=PRESET, n_roots=12, n_conformers=1, seed=7, solvent=sol)
    t.run([c], {})
    sp = t.spectra["x"][0]
    return list(sp.energies_eV), list(sp.oscillator_strengths)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-heavy", type=int, default=28)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()

    pairs = [p for p in json.load(open(PAIRS)) if p["heavy"] <= a.max_heavy]
    pairs.sort(key=lambda p: (p["heavy"], p["smiles"], p["solvent"]))
    done = load_done()

    if a.dry_run:
        todo = [p for p in pairs if any((p["smiles"], p["solvent"], g) not in done for g in ("mmff", "pbe-opt"))]
        print(
            f"{len(pairs)} pairs with <= {a.max_heavy} heavy atoms; "
            f"{len(pairs) - len(todo)} complete; {len(todo)} to do"
        )
        for p in todo:
            print(f"  {p['heavy']:2d} heavy  {p['solvent']:16s} exp {p['exp_nm']:.0f} nm  {p['smiles']}")
        return

    import ferric  # noqa: E402  (imported late so --dry-run needs nothing installed)

    from smeltery import excited
    from smeltery.excited import ExcitedStates, Pose
    from smeltery.model import Candidate

    print("ferric", getattr(ferric, "__version__", "?"), flush=True)

    if a.check:
        # Re-run the smallest finished MMFF record and compare with the stored one.
        recs = [json.loads(ln) for ln in open(OUT)]
        recs = [r for r in recs if r["geometry"] == "mmff" and "error" not in r]
        r0 = min(recs, key=lambda r: (r["heavy"], r["wall_s"]))
        e, f = spectrum(
            r0["smiles"], r0["solvent"], excited.conformers(r0["smiles"], 1, 7)[0], ExcitedStates, Candidate
        )
        d = np.abs(np.array(e[:6]) - np.array(r0["energies_eV"][:6]))
        print(f"{r0['smiles']} in {r0['solvent']}: max |dE| over 6 roots = {d.max():.4f} eV (stored vs recomputed)")
        print(
            "OK"
            if d.max() < 0.02
            else "MISMATCH: check ferric/smeltery versions and thread counts before trusting new records"
        )
        return

    for p in pairs:
        smi, sol = p["smiles"], p["solvent"]
        need = [g for g in ("mmff", "pbe-opt") if (smi, sol, g) not in done]
        if not need:
            continue
        pose, optsec = {}, None
        try:
            pose["mmff"] = excited.conformers(smi, 1, 7)[0]
            if "pbe-opt" in need:
                pose["pbe-opt"], optsec = optimized(smi, ferric, excited, Pose)
        except Exception as e:  # record the failure, still do the MMFF spectrum
            open(OUT, "a").write(
                json.dumps(
                    dict(
                        smiles=smi,
                        solvent=sol,
                        geometry="pbe-opt",
                        exp_nm=p["exp_nm"],
                        heavy=p["heavy"],
                        error=f"{type(e).__name__}: {e}"[:200],
                    )
                )
                + "\n"
            )
            need = ["mmff"]
        for g in need:
            t0 = time.time()
            rec = dict(
                smiles=smi, solvent=sol, geometry=g, exp_nm=p["exp_nm"], heavy=p["heavy"], preset=PRESET, opt_s=optsec
            )
            try:
                rec["energies_eV"], rec["f"] = spectrum(smi, sol, pose[g], ExcitedStates, Candidate)
            except Exception as e:
                rec["error"] = f"{type(e).__name__}: {e}"[:200]
            rec["wall_s"] = round(time.time() - t0)
            open(OUT, "a").write(json.dumps(rec) + "\n")
            print(
                f"{p['heavy']} heavy {sol:14s} {g:8s} {rec['wall_s']} s"
                + (f"  ERROR {rec['error']}" if "error" in rec else ""),
                flush=True,
            )


if __name__ == "__main__":
    sys.exit(main())
