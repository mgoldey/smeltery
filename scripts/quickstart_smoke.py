#!/usr/bin/env python3
"""Run the README's quick start, as written, from a built wheel and nothing else.

    python scripts/quickstart_smoke.py dist/smeltery-*.whl
    python scripts/quickstart_smoke.py --checkout            # "From a checkout" instead, in this one

smeltery 0.1.0 reached PyPI without the commands its README opened with. This reads the commands from README.md ("Get
it" and "Quickstart"), installs the wheel with the extra the README names into a fresh venv, and runs each one in an
empty directory. A served command (`smeltery bench`) passes when it answers with the interface and at least one run; the
rest must exit 0. Works on Linux, macOS and Windows; about a minute.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SECTIONS = ("## Get it", "## Quickstart")
SERVED = "bench"


def commands(readme: str) -> list[list[str]]:
    """The `smeltery` and `pip install` commands of SECTIONS' bash blocks, in order, up to a "### " subsection."""
    out = []
    for heading in SECTIONS:
        if f"\n{heading}\n" not in readme:
            raise SystemExit(f"README.md has no {heading!r} section")
        body = re.split(r"\n#{2,3} ", readme.split(f"\n{heading}\n", 1)[1], maxsplit=1)[0]
        for block in re.findall(r"```bash\n(.*?)```", body, re.S):
            lines = block.replace("\\\n", " ").splitlines()
            out += [shlex.split(line, comments=True) for line in lines if line.strip()]
    return [c for c in out if c]


def checkout(readme: str) -> tuple[list[str], list[str]]:
    """ "From a checkout": the lines after `git clone` that prepare it, and the command that serves Bench."""
    block = readme.split("\n### From a checkout\n", 1)[1].split("```bash\n", 1)[1].split("```", 1)[0]
    clone, *prepare, last = block.strip().splitlines()
    if not clone.startswith("git clone ") or not prepare or SERVED not in last:
        raise SystemExit(f"README.md's checkout steps are not the ones this script knows:\n{block}")
    return prepare, shlex.split(last)


def serve(cmd: list[str], cwd: Path, env: dict[str, str]) -> None:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    url = f"http://127.0.0.1:{port}/"
    p = subprocess.Popen([*(a for a in cmd if a != "--open"), "--port", str(port)], cwd=cwd, env=env)
    try:
        end = time.monotonic() + 90
        while True:
            try:
                with urllib.request.urlopen(url, timeout=5) as r:
                    page = r.read().decode()
                break
            except OSError:
                if p.poll() is not None or time.monotonic() > end:
                    raise SystemExit(f"{shlex.join(cmd)} never answered (exit {p.poll()})") from None
                time.sleep(0.3)
        if '<div id="root"' not in page:
            raise SystemExit(f"{shlex.join(cmd)} serves no interface")
        with urllib.request.urlopen(url + "api/runs", timeout=60) as r:
            runs = json.load(r)
        if not runs:
            raise SystemExit(f"{shlex.join(cmd)} shows no run")
        print(f"  serves the interface and {len(runs)} run(s)", flush=True)
    finally:
        p.terminate()
        p.wait(20)


def main() -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    what = ap.add_mutually_exclusive_group(required=True)
    what.add_argument("wheel", type=Path, nargs="?")
    what.add_argument("--checkout", action="store_true")
    args = ap.parse_args()
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    if args.checkout:
        prepare, last = checkout(readme)
        for line in prepare:
            print("+", line, flush=True)
            subprocess.run([shutil.which("bash") or "bash", "-c", line], cwd=REPO, check=True)
        print("+", shlex.join(last), flush=True)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            serve(last, REPO, {**os.environ, "SMELTERY_BENCH_ROOT": tmp})
        print("the README's checkout steps work here")
        return 0
    wheel, todo = args.wheel.resolve(), commands(readme)
    installs = [c for c in todo if c[:2] == ["pip", "install"]]
    if len(installs) != 1 or not re.fullmatch(r"smeltery\[[\w,-]+\]", installs[0][-1]):
        raise SystemExit(f"expected one `pip install 'smeltery[...]'` in the README, found {installs}")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        venv, work = Path(tmp) / "venv", Path(tmp) / "José" / "work"  # many a home folder on Windows
        work.mkdir(parents=True)
        subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True)
        bindir = venv / ("Scripts" if os.name == "nt" else "bin")
        want = installs[0][-1].replace("smeltery", str(wheel), 1)
        python = str(bindir / "python")
        subprocess.run([python, "-m", "pip", "install", "--quiet", want], check=True)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("SMELTERY_", "PYTHONPATH"))}
        env |= {"PATH": f"{bindir}{os.pathsep}{env['PATH']}", "SMELTERY_BENCH_ROOT": str(work.with_name("bench"))}
        for cmd in todo:
            if cmd[0] != "smeltery":
                continue
            print("+", shlex.join(cmd), flush=True)
            real = [str(bindir / "smeltery"), *cmd[1:]]
            if cmd[1] == SERVED:
                serve(real, work, env)
            else:
                subprocess.run(real, cwd=work, env=env, check=True)
    print("the README's quick start works from this wheel")
    return 0


if __name__ == "__main__":
    sys.exit(main())
