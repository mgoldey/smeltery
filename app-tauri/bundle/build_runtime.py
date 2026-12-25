#!/usr/bin/env python3
"""Build the self-contained runtime the desktop app carries: a private Python with Smeltery installed, plus xTB.

    python app-tauri/bundle/build_runtime.py dist/smeltery-*.whl [--out app-tauri/src-tauri/runtime]

Run it on the system it is for: wheels and the interpreter are that system's own. It needs `uv` and the network.

    runtime/
      python/            python-build-standalone, trimmed, Smeltery and its locked dependencies in site-packages
      engines/xtb/       upstream's xtb binary, parameter files and licences
      LICENSES/          the licence files of everything above
      manifest.json      what is in here, at which version, and what is not and why

The rules this keeps, each of which a relocated Python breaks by default:

* Nothing in it may name the build machine. Console scripts are written with the installer's absolute path to Python, so
  they are replaced by ones that find the interpreter beside themselves; the finished tree is searched for the path.
* No symlinks: the bundler copies files, and Windows has none.
* Bytecode is compiled ahead with `unchecked-hash`. Copying changes modification times, which would invalidate ordinary
  .pyc files, and an installed app cannot rewrite them (a signed macOS app must not).

Dependencies come from uv.lock with their hashes, never from a fresh resolve, so the app is what CI tested.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
WINDOWS = os.name == "nt"

#: Console scripts Smeltery starts by name, looked up beside the interpreter (`pocket/loader.pdb2pqr_exe`) or on PATH.
#: Every other one is dropped.
SCRIPTS = ("smeltery", "pdb2pqr30", "mk_prepare_receptor.py")

#: Parts of the standard distribution nothing here uses.
TRIM = ("idlelib", "tkinter", "turtledemo", "ensurepip", "test", "lib2to3", "pydoc_data")


def target() -> str:
    """This machine's target name, as engines.toml spells it."""
    system = {"Linux": "linux", "Darwin": "macos", "Windows": "windows"}[platform.system()]
    machine = {"x86_64": "x86_64", "AMD64": "x86_64", "arm64": "arm64", "aarch64": "arm64"}[platform.machine()]
    return f"{system}-{machine}"


def run(cmd: list[object], **kw) -> subprocess.CompletedProcess:
    print("+", *cmd, flush=True)
    return subprocess.run([str(c) for c in cmd], check=True, text=True, **kw)


def extras_for(spec: dict, where: str) -> list[str]:
    if where not in spec["extras"]:
        raise SystemExit(f"no app for {where}: ferric publishes no wheel for it (engines.toml [extras])")
    return [*spec["extras"]["all"], *spec["extras"][where]]


# ------------------------------------------------------------------------------------------------ Python


def install_python(version: str, dest: Path) -> Path:
    """python-build-standalone at `dest`; returns its interpreter. uv downloads it and checks its hash."""
    with tempfile.TemporaryDirectory() as tmp:
        run(["uv", "python", "install", version, "--install-dir", tmp, "--no-bin"])
        found = [
            p
            for p in Path(tmp).iterdir()
            if p.is_dir() and not p.is_symlink() and re.fullmatch(r"cpython-\d+\.\d+\.\d+[-+].*", p.name)
        ]
        if len(found) != 1:
            raise SystemExit(f"expected one interpreter from uv, found {[p.name for p in found]}")
        shutil.copytree(found[0], dest, symlinks=True)
    for marker in dest.rglob("EXTERNALLY-MANAGED"):
        marker.unlink()  # it is ours to install into
    return interpreter(dest, version)


def interpreter(root: Path, version: str) -> Path:
    return root / "python.exe" if WINDOWS else root / "bin" / f"python{version}"


UTF8 = b'<activeCodePage xmlns="http://schemas.microsoft.com/SMI/2019/WindowsSettings">UTF-8</activeCodePage>'


def with_utf8_code_page(exe: bytes) -> bytes:
    """A Windows python.exe whose manifest asks for UTF-8 as its code page.

    RDKit hands file names to the C library as bytes, which Windows reads in the old code page of its region: a run in
    the home folder of someone called José could not write its poses. PYTHONUTF8 does not reach C++. The manifest is
    text inside the file; its indentation makes room for the setting, so nothing in the file moves."""
    found = list(re.finditer(rb"<assembly\b.*</assembly>", exe, re.S))
    if len(found) != 1:
        raise SystemExit(f"python.exe: expected one manifest, found {len(found)}")
    old = found[0].group()
    if UTF8 in old:
        return exe
    new = re.sub(rb">\s+<", b"><", old).replace(b"<windowsSettings>", b"<windowsSettings>" + UTF8, 1)
    if UTF8 not in new or len(new) > len(old):
        raise SystemExit("python.exe: its manifest has no place for the UTF-8 code page")
    end = b"</assembly>"
    new = new.removesuffix(end) + b" " * (len(old) - len(new)) + end
    return exe[: found[0].start()] + new + exe[found[0].end() :]


def set_utf8_code_page(python: Path) -> None:
    python.write_bytes(with_utf8_code_page(python.read_bytes()))
    acp = run([python, "-c", "import ctypes; print(ctypes.windll.kernel32.GetACP())"], capture_output=True).stdout
    if acp.strip() != "65001":
        raise SystemExit(f"python.exe still runs in code page {acp.strip()}, not UTF-8 (65001)")


def install_smeltery(python: Path, wheel: Path, extras: list[str]) -> None:
    """The locked dependencies (hash-checked), then the wheel with no dependency resolution of its own."""
    with tempfile.TemporaryDirectory() as tmp:
        req = Path(tmp) / "requirements.txt"
        flags = [a for e in extras for a in ("--extra", e)]
        run(
            ["uv", "export", "--frozen", "--no-dev", "--no-emit-project", "--no-annotate", *flags, "-o", req],
            cwd=REPO,
            stdout=subprocess.DEVNULL,
        )
        pip = ["uv", "pip", "install", "--python", python, "--no-config", "--link-mode", "copy"]
        run([*pip, "--require-hashes", "--no-build", "-r", req])
        run([*pip, "--no-deps", wheel])
    run(["uv", "pip", "check", "--python", python])


def trim(root: Path) -> None:
    """Drop what the app never runs: test suites, Tk, headers, static libraries, installers."""
    lib = root / "Lib" if WINDOWS else next((root / "lib").glob("python3.*"))
    site = lib / "site-packages"
    for name in TRIM:
        shutil.rmtree(lib / name, ignore_errors=True)
    for pattern in ("pip", "pip-*.dist-info", "config-3.*"):
        for p in [*site.glob(pattern), *lib.glob(pattern)]:
            shutil.rmtree(p)
    for name in ("include", "share", "tcl", "libs"):
        shutil.rmtree(root / name, ignore_errors=True)
    for pattern in ("tcl*", "tk*", "itcl*", "thread*", "libtcl*", "libtk*", "pkgconfig"):
        for p in (root / "lib").glob(pattern) if not WINDOWS else ():
            shutil.rmtree(p) if p.is_dir() else p.unlink()
    for p in [*root.rglob("*.a"), *root.rglob("*.pdb.gz"), *lib.rglob("_tkinter*")]:
        p.unlink()
    for p in [*root.rglob("__pycache__")]:
        shutil.rmtree(p)
    # numpy's own tests stay: numpy.testing, which scipy imports, reads a module from them.
    for package in ("pandas", "scipy"):
        for p in [q for q in (site / package).rglob("tests") if q.is_dir()]:
            shutil.rmtree(p)
    for name in ("plotly/labextension", "rdkit-stubs"):
        shutil.rmtree(site / name, ignore_errors=True)
    if sys.platform == "linux":  # the interpreter there is statically linked; the shared copy is for embedding it
        for p in (root / "lib").glob("libpython3*.so*"):
            p.unlink()


def drop_symlinks(root: Path) -> None:
    """Links to files inside the tree become the file when something needs that name, and go otherwise."""
    for p in [q for q in root.rglob("*") if q.is_symlink()]:
        real = p.resolve()
        p.unlink()
        # libpython3.12.dylib is loaded by the exact name the interpreter was linked with, which may be the link's
        if real.is_file() and real.is_relative_to(root.resolve()) and p.suffix in (".dylib", ".so"):
            shutil.copy2(real, p)


#: A script that finds Python beside itself wherever it is copied: sh runs line 2, Python sees a string.
POSIX_SCRIPT = """#!/bin/sh
'''exec' "$(dirname -- "$(realpath -- "$0")")/{python}" "$0" "$@"
' '''
import sys

from {module} import {top}

sys.exit({func}())
"""
WINDOWS_SCRIPT = """@"%~dp0..\\python.exe" -c "import sys; from {module} import {top}; sys.exit({func}())" %*\r\n"""


def write_scripts(python: Path, root: Path) -> list[str]:
    """Replace every console script with relocatable ones for SCRIPTS; returns the names written."""
    listing = run(
        [
            python,
            "-c",
            "import json, importlib.metadata as m; "
            "print(json.dumps({e.name: e.value for e in m.entry_points(group='console_scripts')}))",
        ],
        capture_output=True,
    ).stdout
    entries = json.loads(listing)
    bindir = root / "Scripts" if WINDOWS else root / "bin"
    keep = {python.name}
    for p in bindir.iterdir() if bindir.is_dir() else ():
        if p.name not in keep and p.is_file():
            p.unlink()
    bindir.mkdir(exist_ok=True)
    written = []
    for name in SCRIPTS:
        if name not in entries:
            continue
        module, func = entries[name].split(":")
        fields = {"python": python.name, "module": module, "func": func, "top": func.split(".")[0]}
        path = bindir / (f"{name}.cmd" if WINDOWS else name)
        path.write_text((WINDOWS_SCRIPT if WINDOWS else POSIX_SCRIPT).format(**fields), newline="")
        path.chmod(0o755)
        written.append(name)
    return written


def compile_bytecode(python: Path, root: Path) -> None:
    # Some packages ship files no Python can compile (templates, py2 leftovers), so a non-zero exit is not a failure.
    lib = root / "Lib" if WINDOWS else next((root / "lib").glob("python3.*"))
    subprocess.run(
        [str(python), "-m", "compileall", "-q", "-j", "0", "--invalidation-mode", "unchecked-hash", str(lib)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )


_BINARY = (".pyc", ".so", ".dylib", ".dll", ".pyd", ".exe")


def leaks(root: Path, *needles: Path) -> list[str]:
    """Text files that name a path of the build machine. `direct_url.json` is checked too: it is where pip says so."""
    wanted = [str(n).encode() for n in needles] + [n.as_posix().encode() for n in needles]
    out = []
    for p in root.rglob("*"):
        if p.is_file() and p.suffix not in _BINARY and p.stat().st_size < 2**22:
            data = p.read_bytes()
            if any(w in data for w in wanted):
                out.append(p.relative_to(root).as_posix())
    return sorted(out)


# ------------------------------------------------------------------------------------------------ engines


def fetch(url: str, sha256: str, dest: Path) -> Path:
    path = dest / url.rsplit("/", 1)[1]
    print("+ fetch", url, flush=True)
    with urllib.request.urlopen(url) as r, open(path, "wb") as f:
        shutil.copyfileobj(r, f)
    got = hashlib.sha256(path.read_bytes()).hexdigest()
    if got != sha256:
        raise SystemExit(f"{url}: sha256 is {got}, expected {sha256}")
    return path


def install_xtb(spec: dict, dest: Path) -> None:
    """The binary, its parameter files and its licences; not its headers, static libraries or manual."""
    with tempfile.TemporaryDirectory() as tmp:
        archive = fetch(spec["url"], spec["sha256"], Path(tmp))
        unpacked = Path(tmp) / "x"
        if archive.suffix == ".zip":
            with zipfile.ZipFile(archive) as z:
                z.extractall(unpacked)
        else:
            with tarfile.open(archive) as t:
                t.extractall(unpacked, filter="data")
        (top,) = unpacked.iterdir()
        for p in (top / "bin").iterdir():
            if p.name in ("xtb", "xtb.exe") or p.suffix == ".dll":
                (dest / "bin").mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, dest / "bin" / p.name)
                (dest / "bin" / p.name).chmod(0o755)
        for part in ("share/xtb", "share/licenses"):
            if (top / part).is_dir():
                shutil.copytree(top / part, dest / part)
        for lib in (top / "lib").glob("*.dylib") if (top / "lib").is_dir() else ():
            (dest / "lib").mkdir(exist_ok=True)
            shutil.copy2(lib, dest / "lib" / lib.name, follow_symlinks=True)


# ------------------------------------------------------------------------------------------------ licences, manifest


def collect_licences(python: Path, root: Path, xtb: Path, dest: Path) -> dict[str, str]:
    """Copy every installed distribution's licence files; return {distribution: version}."""
    code = """
import importlib.metadata as m, json, re
out, wanted = {}, re.compile(r'(?i)(^|/)(licen[cs]e|copying|notice|authors)')
for d in m.distributions():
    files = [str(d.locate_file(f)) for f in d.files or []
             if wanted.search(str(f)) and not str(f).endswith(('.py', '.pyc'))]
    out[d.metadata['Name']] = [d.version, files]
print(json.dumps(out))
"""
    found = json.loads(run([python, "-c", code], capture_output=True).stdout)
    versions = {}
    for name, (version, files) in sorted(found.items()):
        versions[name] = version
        for f in files:
            if Path(f).is_file():
                (dest / name).mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, dest / name / Path(f).name)
    if (xtb / "share" / "licenses").is_dir():
        shutil.copytree(xtb / "share" / "licenses", dest / "xtb", dirs_exist_ok=True)
        shutil.rmtree(xtb / "share" / "licenses")
    candidates = (root / "LICENSE.txt", *root.glob("lib/python3.*/LICENSE.txt"))
    python_licence = next((p for p in candidates if p.is_file()), None)
    if python_licence:
        (dest / "python").mkdir(parents=True, exist_ok=True)
        shutil.copy2(python_licence, dest / "python" / "LICENSE.txt")
    return versions


def size_mb(path: Path) -> float:
    return round(sum(p.stat().st_size for p in path.rglob("*") if p.is_file()) / 1e6, 1)


def build(wheel: Path, out: Path) -> dict:
    spec = tomllib.loads((HERE / "engines.toml").read_text(encoding="utf-8"))
    where = target()
    extras = extras_for(spec, where)
    if out.exists():
        if any(out.iterdir()) and not (out / "manifest.json").is_file():
            raise SystemExit(f"{out} is not a runtime this script built; not replacing it")
        shutil.rmtree(out)
    out.mkdir(parents=True)
    root = out / "python"
    python = install_python(spec["python"], root)
    if WINDOWS:
        set_utf8_code_page(python)
    install_smeltery(python, wheel, extras)
    trim(root)
    scripts = write_scripts(python, root)
    drop_symlinks(root)
    xtb = out / "engines" / "xtb"
    install_xtb(spec["xtb"][where], xtb)
    versions = collect_licences(python, root, xtb, out / "LICENSES")
    compile_bytecode(python, root)
    for record in root.rglob("direct_url.json"):
        record.unlink()  # names the build machine's wheel path; the manifest has the wheel's name and hash
    bad = leaks(out, REPO, out.resolve().parent)
    if bad:
        raise SystemExit(f"these files name the build machine: {bad[:20]}")
    absent = {}
    if "vina" not in versions:
        absent["vina"] = spec["absent"][f"vina-{where}"]
    manifest = {
        "schema": "smeltery.app-runtime/1",
        "target": where,
        "python": spec["python"],
        "smeltery": versions["smeltery"],
        "wheel": {"name": wheel.name, "sha256": hashlib.sha256(wheel.read_bytes()).hexdigest()},
        "ferric": versions["ferric"],
        "engines": {"xtb": {"version": spec["xtb"][where]["version"], "source": spec["xtb"]["source"]}},
        "absent": absent,
        "scripts": scripts,
        "packages": versions,
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return manifest


def semver(version: str) -> str:
    """The app's version from the package's: Tauri wants semver, hatch-vcs gives PEP 440.

    1.2.3 stays; 0.1.1.dev178+g88cdbac becomes 0.1.1-178. A numeric-only pre-release is what Windows accepts."""
    m = re.match(r"(\d+)\.(\d+)\.(\d+)(?:\.?(?:dev|rc|a|b)(\d+))?", version)
    if not m:
        raise ValueError(f"cannot read a version from {version!r}")
    return ".".join(m.group(1, 2, 3)) + (f"-{int(m.group(4))}" if m.group(4) else "")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("wheel", type=Path)
    ap.add_argument("--out", type=Path, default=REPO / "app-tauri" / "src-tauri" / "runtime")
    args = ap.parse_args(argv)
    m = build(args.wheel.resolve(), args.out)
    # The version belongs to the wheel, so the overlay that turns bundling on is written here rather than by hand.
    overlay = {"version": semver(m["smeltery"]), "bundle": {"resources": {"runtime/": "runtime/"}}}
    (args.out.parent / "tauri.bundled.conf.json").write_text(json.dumps(overlay, indent=2) + "\n", encoding="utf-8")
    parts = ", ".join(f"{p.name} {size_mb(p)} MB" for p in sorted(args.out.iterdir()) if p.is_dir())
    print(f"runtime for {m['target']}: smeltery {m['smeltery']}, ferric {m['ferric']}; {parts}")
    for name, why in m["absent"].items():
        print(f"  without {name}: {why}")
    return 0


if __name__ == "__main__":
    if sys.version_info < (3, 11):
        raise SystemExit("needs Python 3.11 or newer (tomllib)")
    sys.exit(main())
