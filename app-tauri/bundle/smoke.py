#!/usr/bin/env python3
"""Open the installed app the way a person would, and check that it works. Linux, macOS and Windows.

    python app-tauri/bundle/smoke.py PATH/TO/smeltery-app --shots shots/

1. First start on an empty workspace: the server comes up, the example runs are there, the engines answer.
2. A run started through Bench finishes, using Ferric, MMFF94, pose relaxation (scipy) and the bundled xTB.
3. Closing the window stops the server and leaves no process.
4. Second start: the window itself loads Bench (seen in the server's access log, not assumed).
5. Closing while a run computes, told to stop runs, stops it too.
6. A second copy on the same workspace starts no second server.

It uses nothing of Smeltery's but the app: no import, no checkout, a workspace with a space and an accent in its path.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

WINDOWS, MACOS = os.name == "nt", sys.platform == "darwin"
CHECK = Path(__file__).with_name("check.toml")
START_TIMEOUT_S = 200


def wait(what: str, ready, timeout: float, every: float = 0.25):
    """`ready()`'s first truthy value; an error that names what never happened."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if got := ready():
            return got
        time.sleep(every)
    raise AssertionError(f"after {timeout:g} s: {what}")


def processes(root: Path) -> list[str]:
    """Command lines of running processes that mention the workspace, by the plain end of its name: Windows prints the
    accent in another encoding than it is read back in."""
    needle = root.name.partition("ö")[2]
    if WINDOWS:
        cmd = ["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process | % { $_.CommandLine }"]
    else:
        cmd = ["ps", "-axww", "-o", "args="]
    out = subprocess.run(cmd, capture_output=True, text=True, errors="replace").stdout
    return [line for line in out.splitlines() if needle in line and "smoke.py" not in line and "Get-Cim" not in line]


class App:
    def __init__(self, exe: Path, root: Path, shots: Path, **env: str) -> None:
        self.root, self.shots = root, shots
        scratch = root.with_name("tempörary")  # where xTB works; a Windows user's name is in the path of both
        scratch.mkdir(exist_ok=True)
        temp = dict.fromkeys(("TMPDIR",) if not WINDOWS else ("TEMP", "TMP"), str(scratch))
        self.out = Path(tempfile.mkstemp(prefix="smeltery-app-", suffix=".log")[1])
        with open(self.out, "wb") as fh:
            self.proc = subprocess.Popen(
                [str(exe)],
                stdout=fh,
                stderr=subprocess.STDOUT,
                env={
                    **os.environ,
                    "SMELTERY_BENCH_ROOT": str(root),
                    "SMELTERY_BENCH_LOG_LEVEL": "debug",
                    **temp,
                    **env,
                },
            )

    def said(self) -> str:
        return self.out.read_text(encoding="utf-8", errors="replace")

    def log(self) -> str:
        p = self.root / ".smeltery" / "bench" / "app.log"
        return p.read_text(encoding="utf-8", errors="replace") if p.is_file() else ""

    def url(self) -> str:
        def found():
            if self.proc.poll() is not None:
                raise AssertionError(f"the app exited with {self.proc.returncode} before its server was up")
            return re.search(r"server at (http://127\.0\.0\.1:\d+/)", self.said())

        return wait("the app's server never came up", found, START_TIMEOUT_S).group(1)

    def close(self, timeout: float = 45) -> float:
        """Close the window as a person would; returns the seconds until the app was gone."""
        began = time.monotonic()
        if WINDOWS:
            subprocess.run(["taskkill", "/PID", str(self.proc.pid)], check=True, capture_output=True)  # WM_CLOSE
        elif MACOS:
            subprocess.run(["osascript", "-e", 'tell application id "dev.smeltery.bench" to quit'], check=False)
        else:
            subprocess.run(["wmctrl", "-c", "Smeltery"], check=True)
        try:
            self.proc.wait(timeout)
        except subprocess.TimeoutExpired:
            raise AssertionError(f"the app did not close within {timeout:g} s") from None
        return time.monotonic() - began

    def shot(self, name: str) -> None:
        self.shots.mkdir(parents=True, exist_ok=True)
        path = str(self.shots / f"{name}.png")
        if WINDOWS:
            script = (
                "Add-Type -AssemblyName System.Windows.Forms,System.Drawing; "
                "$b=[System.Windows.Forms.SystemInformation]::VirtualScreen; "
                "$i=New-Object System.Drawing.Bitmap $b.Width,$b.Height; "
                "$g=[System.Drawing.Graphics]::FromImage($i); "
                "$g.CopyFromScreen($b.Location,[System.Drawing.Point]::Empty,$b.Size); "
                f"$i.Save('{path}')"
            )
            cmd = ["powershell", "-NoProfile", "-Command", script]
        else:
            cmd = ["screencapture", "-x", path] if MACOS else ["import", "-window", "root", path]
        subprocess.run(cmd, check=False, capture_output=True)  # a picture is for people; its absence fails nothing


def api(url: str, path: str, body: dict | None = None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url + path, data=data, headers={"content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def launch(app: App, url: str, pipeline: str, out: str) -> str:
    return api(url, f"api/pipelines/{pipeline}/launch", {"out": out})["id"]


def task(url: str, tid: str) -> dict:
    return next(t for t in api(url, "api/tasks") if t["id"] == tid)


def first_start(exe: Path, root: Path, shots: Path) -> None:
    app = App(exe, root, shots)
    began = time.monotonic()
    time.sleep(1.5)
    app.shot("1-starting")
    url = app.url()
    print(f"  server up {time.monotonic() - began:.1f} s after opening", flush=True)
    runs = api(url, "api/runs")
    assert len(runs) >= 6, f"expected the example runs, got {len(runs)}"
    print(f"  {len(runs)} finished example runs")
    time.sleep(6)
    app.shot("2-first-screen")

    folder = root / "pipelines" / "app-check"
    folder.mkdir()
    shutil.copy(CHECK, folder / "config.toml")
    out = root / "out" / "app-check"
    tid = launch(app, url, "app-check", str(out))
    done = wait(
        "the run started from the app never ended",
        lambda: t if (t := task(url, tid))["status"] not in ("queued", "running") else None,
        240,
    )
    if done["status"] != "succeeded":
        raise AssertionError(f"the run ended as {done}\n{api(url, f'api/tasks/{tid}/log')['log']}")
    (record,) = out.glob("run-*.json")
    got = json.loads(record.read_text(encoding="utf-8"))
    row = got["results"]["paired_ddE"]["fluoro"]
    tiers = [t["name"] for t in got["tiers"]]
    print(f"  a run started from the app finished: ddE {row['mean']:+.4f} +/- {row['sem']:.4f}, tiers {tiers}")
    logged = (out / "calcs.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(logged) > 2, f"the run logged {len(logged)} calculation(s): it cannot have gone past its second"
    assert "\r" not in api(url, f"api/tasks/{tid}/log")["log"], "the run's log came back with stray carriage returns"
    print(f"  {len(logged)} calculations logged, and Bench can show the run's log")
    assert any("xtb" in t or "gfn2" in t for t in tiers), f"the bundled xTB did not take part: {tiers}"
    assert processes(root), "the server's process is not listed, so its absence later would say nothing"
    print(f"  closed in {app.close():.1f} s")
    nothing_left(root, "after closing")


def second_start(exe: Path, root: Path, shots: Path) -> None:
    app = App(exe, root, shots, SMELTERY_APP_ON_CLOSE="stop")
    url = app.url()
    wait("the window never loaded Bench's own files", lambda: "GET /assets/" in app.log(), 60)
    wait("the page in the window never asked for the runs", lambda: "GET /api/runs" in app.log(), 60)
    print("  the window loaded Bench and Bench read the runs")
    time.sleep(3)
    app.shot("3-bench")

    twin = App(exe, root, shots)
    time.sleep(8)
    twin.shot("4-already-open")
    assert "server at" not in twin.said(), "a second copy started a second server on the same workspace"
    print("  a second copy started no second server")
    twin.proc.terminate()
    twin.proc.wait(20)

    tid = launch(app, url, "benzoic-rhf", str(root / "out" / "long"))
    wait("the long run never started", lambda: task(url, tid)["status"] == "running", 60)
    time.sleep(4)  # into its first SCF
    print(f"  closed with a run computing, told to stop it, in {app.close():.1f} s")
    nothing_left(root, "after closing with a run computing")


def nothing_left(root: Path, when: str) -> None:
    def gone():
        return not processes(root)

    try:
        wait(f"processes left {when}", gone, 20)
    except AssertionError as e:
        raise AssertionError(f"{e}: {processes(root)}") from None
    print(f"  no process left {when}")


def main() -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("app", type=Path)
    ap.add_argument("--shots", type=Path, default=Path("shots"))
    args = ap.parse_args()
    base = Path(tempfile.mkdtemp(prefix="smeltery-smoke-"))
    root = base / f"My wörk {os.getpid()}"
    failed = False
    try:
        for step in (first_start, second_start):
            print(f"{step.__name__.replace('_', ' ')}:", flush=True)
            step(args.app.resolve(), root, args.shots)
    except (AssertionError, OSError, KeyError, ValueError) as e:
        failed = True
        print(f"FAILED: {e}", file=sys.stderr)
        for p in sorted(Path(tempfile.gettempdir()).glob("smeltery-app-*.log")):
            print(f"--- {p.name}\n{p.read_text(encoding='utf-8', errors='replace')[-3000:]}", file=sys.stderr)
        log = root / ".smeltery" / "bench" / "app.log"
        if log.is_file():
            print(f"--- app.log\n{log.read_text(encoding='utf-8', errors='replace')[-6000:]}", file=sys.stderr)
        if not WINDOWS:
            subprocess.run(["pkill", "-f", root.name.partition("ö")[2]], check=False)
    return 1 if failed else 0


if __name__ == "__main__":
    if not WINDOWS:
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    sys.exit(main())
