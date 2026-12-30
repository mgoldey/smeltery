"""Regenerate the example runs under each shipped example's `run` directory.

    .venv/bin/python scripts/build_prebuilt.py [name ...] [--force]

Each run is `smeltery run <name>/pipeline.toml --out <name>/run`, so it re-runs from its own folder.
An existing run is never overwritten unless --force. `docking` and `structure` need the docking and
posebusters extras and pdb2pqr30 on PATH; every other example needs only the base install.

Two packages ship examples, and both are built here: the prebuilts (`smeltery.prebuilt`) and the workflow
examples (`smeltery.workflows.examples`), which ask a question about a method rather than ranking candidates.
A run is a run either way -- `smeltery run` dispatches on the config -- so the only difference is which folder
the example lives in.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src" / "smeltery"
PREBUILT = SRC / "prebuilt"
WORKFLOW_EXAMPLES = SRC / "workflows" / "examples"
#: The stage store every build reads and writes (smeltery.reuse), outside the run folder a failed build deletes; a
#: build that failed partway, or a rebuild of unchanged code and inputs, recomputes nothing already stored.
STAGES = Path(__file__).resolve().parent.parent / ".cache" / "stages"
NEEDS = {
    "benzoic-rhf": "the base install (RHF: ~219 s on 2 cores, measured 2026-11-04)",
    "benzoic-pbe": "the base install (PBE: 88 s on 2 cores, measured 2026-11-04)",
    "docking": "the docking and posebusters extras and pdb2pqr30 on PATH",
    "structure": "the docking and posebusters extras and pdb2pqr30 on PATH",
    "azo-dyes": "the base install, about 45 min per dye on 8 cores and up to ~9 GB for one TDA-PCM solve "
    "(set FERRIC_MEM_BUDGET_GB if ferric refuses its default budget); resumes molecule by molecule",
    # The workflow examples. Each answers a question about a method, so its run is small and quick, and shipping
    # it is what lets somebody read the answer before deciding whether to spend the minutes on their own.
    "alkane-benchmark": "the base install (99 s on 4 cores, measured 2026-12-26)",
    "conformer-ladder": "the base install (2 min 47 s on 4 cores, measured 2026-12-26)",
    "proton-relay": "the base install (3 min 8 s on 4 cores, measured 2026-12-26)",
}


def folder_of(name: str) -> Path:
    """The package `name` ships in. Two packages cannot hold one name (`bench.adapters.prebuilt_source.names`)."""
    return next(
        (r / name for r in (PREBUILT, WORKFLOW_EXAMPLES) if (r / name / "pipeline.toml").is_file()),
        PREBUILT / name,
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("names", nargs="*", help=f"subset of {', '.join(NEEDS)} (default: all)")
    ap.add_argument("--force", action="store_true", help="replace an existing run/ directory")
    args = ap.parse_args(argv)
    names = args.names or list(NEEDS)
    unknown = [n for n in names if n not in NEEDS]
    if unknown:
        ap.error(f"unknown pipeline(s): {', '.join(unknown)}")
    existing = [n for n in names if (folder_of(n) / "run").exists()]
    if existing and not args.force:
        print(f"refusing to overwrite existing run(s): {', '.join(existing)} (use --force)", file=sys.stderr)
        return 2
    # The running interpreter's bin directory goes first, so .venv/bin/python uses .venv's pdb2pqr30.
    env = dict(os.environ, PATH=str(Path(sys.executable).parent) + os.pathsep + os.environ.get("PATH", ""))
    print(f"pdb2pqr30: {shutil.which('pdb2pqr30', path=env['PATH'])}", flush=True)
    for name in names:
        folder = folder_of(name)
        print(f"== {name}: needs {NEEDS[name]}", flush=True)
        tmp = folder / "run.new"
        shutil.rmtree(tmp, ignore_errors=True)
        cmd = [sys.executable, "-m", "smeltery", "run", str(folder / "pipeline.toml"), "--out", str(tmp)]
        # one stage store for every build (smeltery.reuse): a failed or repeated build reuses what was computed
        cmd += ["--stage-cache", str(STAGES)]
        if subprocess.run(cmd, check=False, env=env).returncode != 0:
            shutil.rmtree(tmp, ignore_errors=True)
            print(f"{name}: run failed; any existing run/ is kept", file=sys.stderr)
            return 1
        shutil.rmtree(folder / "run", ignore_errors=True)
        tmp.rename(folder / "run")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
