"""What the desktop app runs inside its own Python. Two commands:

    python -I serve.py serve ROOT PORT [--demo]   the Bench server, until standard input closes
    python -I serve.py engines                    what this install can compute, as JSON

`serve` is `smeltery bench` plus one rule: it ends when the app that started it goes away. The app holds the other end
of standard input and closes it to stop the server; a crashed or killed app closes it too. That is one mechanism on
three systems, where signals are not (Windows has no SIGTERM to send), and it leaves no server behind.
Runs the server started are separate processes and are not ended here: the app asks the person about those first.
"""

from __future__ import annotations

import importlib.util
import json
import os
import signal
import sys
import threading
import time

STOP_AGAIN_AFTER_S = 3.0  # a page holding a connection open keeps uvicorn waiting; a second interrupt does not
GIVE_UP_AFTER_S = 8.0


def _stop_with_parent() -> None:
    try:
        while os.read(0, 4096):
            pass
    except OSError:
        pass
    signal.raise_signal(signal.SIGINT)
    time.sleep(STOP_AGAIN_AFTER_S)
    signal.raise_signal(signal.SIGINT)
    time.sleep(GIVE_UP_AFTER_S - STOP_AGAIN_AFTER_S)
    os._exit(0)


def serve(root: str, port: str, demo: bool) -> int:
    from smeltery.bench.app import main

    threading.Thread(target=_stop_with_parent, name="stop-with-parent", daemon=True).start()
    try:
        return main([root, "--host", "127.0.0.1", "--port", port, *(["--demo"] if demo else [])])
    except KeyboardInterrupt:
        return 0


def _has(*modules: str) -> bool:
    return all(importlib.util.find_spec(m) is not None for m in modules)


def engines(absent: dict[str, str] | None = None) -> list[dict[str, object]]:
    """Each kind of work Smeltery does, whether this install can do it, and what to do when it cannot.

    Asked of Smeltery's own lookups, not of a list made at build time, so an engine the person installed later counts.
    `absent` holds the packager's reasons, from the runtime's manifest."""
    from importlib.metadata import version

    from smeltery.pocket.loader import pdb2pqr_exe
    from smeltery.tiers import xtb_path, xtb_version

    absent = absent or {}
    out: list[dict[str, object]] = []

    def add(name: str, does: str, ready: bool, detail: str) -> None:
        out.append({"name": name, "does": does, "ready": ready, "detail": detail})

    def dist(name: str) -> str:
        return f"{name} {version(name)}"

    add("Ferric", "Quantum chemistry: the energies every ranking rests on", _has("ferric"), dist("ferric"))
    add("MMFF94", "Strain check on each pose, and relaxing a substituent", _has("rdkit"), dist("rdkit"))
    xtb = xtb_version() if xtb_path() else None
    add(
        "GFN2-xTB",
        "A fast quantum check between the force field and Ferric",
        xtb is not None,
        f"xtb {xtb}"
        if xtb
        else "The xtb program was not found. Install version 6.7 or newer where a terminal finds it, then restart.",
    )
    pdb2pqr = pdb2pqr_exe() is not None
    add(
        "PDB2PQR",
        "Charges for a protein pocket given as a PDB file",
        pdb2pqr,
        dist("pdb2pqr") if pdb2pqr else "pdb2pqr30 was not found. Give the pocket as a .pqr file, or place charges.",
    )
    poses = _has("posebusters")
    add("PoseBusters", "Rejects poses that are not physically plausible", poses, dist("posebusters") if poses else "")
    vina = _has("vina", "meeko")
    add(
        "Vina",
        "Docking: finding poses in a pocket when you have none",
        vina,
        dist("vina")
        if vina
        else absent.get("vina", "Vina and Meeko are not installed: pip install 'smeltery[docking]'"),
    )
    return out


def main(argv: list[str]) -> int:
    if len(argv) >= 3 and argv[0] == "serve":
        return serve(argv[1], argv[2], "--demo" in argv[3:])
    if argv[:1] == ["engines"]:
        absent = {}
        if len(argv) > 1 and os.path.isfile(argv[1]):
            with open(argv[1], encoding="utf-8") as fh:
                absent = json.load(fh).get("absent") or {}
        print(json.dumps(engines(absent)))
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
