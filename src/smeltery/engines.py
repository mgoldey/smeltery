"""What a block runs on: the engines a stage drives, each one's build, and whether that build can be verified.

A block's identity is **(engine, engine version, task, parameters)** and that identity is the cache key. This module
owns the first two of the four.

**Why a version string is not an identity.** An engine's `--version` is self-reported, and nothing about it is
immutable: `xtb 6.7.1` from conda, from apt and from source are three different programs, linked against three
different libxtb builds, under one string. `smeltery.record._distribution_identity` already reasons this way about
Python packages ("conda rebuilds one version under several build strings, so it pins nothing on its own"), and the
stage cache ignored it: the key carried ferric, Python and numpy and nothing else, so a stage computed under one xtb
was served under another. So an engine's identity in the key is the strongest thing that can be read about it:

* a **binary** -> the sha256 of the file on PATH. Immutable by construction, and the way an engine whose version
  string verifies nothing becomes cacheable instead of uncacheable. It is NECESSARY, NOT SUFFICIENT: it does not
  cover the shared libraries the binary loads (a dynamically linked `xtb` gets its numbers from `libxtb.so`) nor the
  parameter files under `XTBPATH`. The provenance sentence says so; a wrong answer here costs a wrong reuse, so the
  limit is stated rather than hidden.
* a **Python distribution** -> `smeltery.record.package_identity`'s ladder: a build stamp, a git install or an
  immutable index release is VERIFIED; a conda or distro install is INFERRED and is refused, exactly as ferric's is.

**What is refused.** `refusal()` asks the same question of every declared engine that `smeltery.reuse.refusal` asked
of ferric alone: can this build be named? An engine that is not installed, whose file cannot be read, or whose
distribution is only inferred, refuses reuse for the stages that declare it -- and only for those, so a stage that
drives ferric alone is unaffected by an unverifiable xtb.

**The guard** (`enforce`) reads the installed engine and refuses the run when it differs from what the block
declares. What the probe survives, and what it does not, is in `check`'s docstring.
"""

from __future__ import annotations

import dataclasses
import functools
import os
import re
import shutil
import subprocess
from collections.abc import Mapping

#: A version string has to start with a digit. `xtb --version` prints a banner, and `tiers.xtb_version` falls back to
#: the WHOLE of stdout+stderr when its regex does not match, so "normal termination of xtb" arrives here as a
#: "version"; it is not one, and a pin may not be judged against it.
_VERSION_RE = re.compile(r"\d")
#: A pin naming a build rather than a version: `sha256:<hex>`.
SHA_PREFIX = "sha256:"


#: What an engine is asked to do, the third part of a block's identity. A single point, a geometry optimization and
#: a frequency are DIFFERENT TASKS OF ONE ENGINE, not one block with a hidden switch, so they key apart: the cache
#: can no longer serve an optimized geometry where a single point was asked for.
TASKS: tuple[tuple[str, str], ...] = (
    ("single_point", "One energy (and its properties) at a geometry given, not changed"),
    ("geometry_optimization", "Relax a geometry to a stationary point"),
    ("transition_state", "Climb to the saddle point between two minima"),
    ("reaction_path", "Join two geometries by a path, or walk down both sides of a saddle point"),
    ("frequency", "Second derivatives: normal modes, zero-point and thermal corrections"),
    ("excited_states", "Vertical excitations at a geometry given, not changed"),
    ("conformer_search", "Build or search geometries of one molecule"),
    ("docking_search", "Search a ligand's placements in a receptor"),
    ("prepare", "Turn inputs into what a later task reads (a receptor, a field, a pairing)"),
    ("descriptors", "Properties and heuristics read from the molecular graph alone"),
    ("rank", "Arithmetic over measurements: no engine of its own"),
    ("analysis", "A report computed from a run's own results"),
)
TASK_KEYS = tuple(t for t, _ in TASKS)

#: What a block does to the geometry it is handed. A pipeline pairs an analogue's pose to its parent's by copying the
#: common core exactly, so that pose noise cancels in a difference; whether a later block keeps that core fixed decides
#: whether the cancellation survives it. Three blocks treat it three ways and nothing said so, which is the reason this
#: vocabulary exists: a reader of the code gets it wrong.
GEOMETRY: tuple[tuple[str, str], ...] = (
    ("reads", "Changes no geometry: it measures, gates or relaxes a private copy"),
    ("rigid", "Moves a pose as one body; no atom moves relative to another, so a difference still cancels"),
    ("holds_core", "Relaxes a pose with the parent-mapped core held fixed, returned unchanged"),
    ("moves_core", "Relaxes a pose with nothing held, so the mapped core moves too"),
)
GEOMETRY_KEYS = tuple(g for g, _ in GEOMETRY)


def check_geometry(geometry: str | None, who: str) -> None:
    """Refuse a stance outside the vocabulary. None is "not stated", which a screen shows as such rather than
    guessing: a wrong guess here reads as a promise that a core is safe."""
    if geometry is not None and geometry not in GEOMETRY_KEYS:
        raise ValueError(f"{who}: unknown geometry {geometry!r}; one of {list(GEOMETRY_KEYS)}")


def check_task(task: str | None, who: str) -> None:
    """Refuse a task outside the vocabulary: a typo must not quietly become a cache key of its own."""
    if task is not None and task not in TASK_KEYS:
        raise ValueError(f"{who}: unknown task {task!r}; one of {list(TASK_KEYS)}")


class EnginePinError(RuntimeError):
    """An engine the run drives is not the build the pipeline declares."""


@dataclasses.dataclass(frozen=True)
class Engine:
    """One engine smeltery drives. `kind` is how its build is read, not what it computes."""

    name: str
    kind: str  # "python" | "binary"
    dist: str | None = None  # python: the installed distribution
    module: str | None = None  # python: the module carrying a `__build__` stamp (defaults to `dist`)
    binary: str | None = None  # binary: the executable looked for on PATH
    summary: str = ""

    def __post_init__(self) -> None:
        if self.kind not in ("python", "binary"):
            raise ValueError(f"engine {self.name!r}: unknown kind {self.kind!r}")
        if (self.kind == "python") != (self.dist is not None):
            raise ValueError(f"engine {self.name!r}: a python engine names a distribution and only it")
        if (self.kind == "binary") != (self.binary is not None):
            raise ValueError(f"engine {self.name!r}: a binary engine names an executable and only it")


#: Every engine a stage may declare. A name not here cannot be declared: an engine whose build nothing reads is
#: exactly the silent case this module exists to end.
ENGINES: dict[str, Engine] = {
    e.name: e
    for e in (
        Engine("ferric", "python", dist="ferric", module="ferric", summary="wavefunction and DFT (SCF, RPA, ADC)"),
        Engine("xtb", "binary", binary="xtb", summary="GFN2-xTB, driven as a subprocess"),
        Engine("vina", "python", dist="vina", module="vina", summary="AutoDock Vina docking search"),
        Engine("meeko", "python", dist="meeko", module="meeko", summary="Vina's ligand and receptor preparation"),
        Engine("rdkit", "python", dist="rdkit", module="rdkit", summary="ETKDG conformers, MMFF94, MCS"),
        Engine("openmm", "python", dist="openmm", module="openmm", summary="molecular mechanics"),
        Engine("pdb2pqr", "binary", binary="pdb2pqr30", summary="receptor protonation and charges"),
    )
}


def known() -> tuple[str, ...]:
    return tuple(sorted(ENGINES))


def _stat(path: str) -> tuple[int, int] | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


@functools.lru_cache(maxsize=None)
def _file_sha(path: str, mtime_ns: int, size: int) -> str | None:
    from .record import file_sha256

    try:
        return file_sha256(path)
    except OSError:
        return None


@functools.lru_cache(maxsize=None)
def _probe_version(name: str, path: str, mtime_ns: int, size: int) -> str | None:
    """`<binary> --version`, cached per file: one run reads one answer, and `settings()` stops forking per call."""
    if name == "xtb":  # xtb needs its own library and parameter paths to start at all
        from .tiers import xtb_version

        return xtb_version()
    try:
        out = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=60)  # noqa: S603
    except (OSError, subprocess.SubprocessError):
        return None
    text = (out.stdout + out.stderr).strip()
    m = re.search(r"(\d[\w.+-]*)", text)
    return m.group(1) if m else (text or None)


def _binary_identity(eng: Engine) -> dict:
    assert eng.binary is not None
    path = shutil.which(eng.binary)
    ident: dict = {
        "kind": "binary",
        "binary": eng.binary,
        "path": path,
        "sha256": None,
        "version": None,
        "provenance": f"UNKNOWN: {eng.binary} is not on PATH",
    }
    if path is None:
        return ident
    st = _stat(path)
    sha = None if st is None else _file_sha(path, *st)
    ident["sha256"] = sha
    ident["version"] = None if st is None else _probe_version(eng.name, path, *st)
    ident["provenance"] = (
        f"VERIFIED: sha256 of the {eng.binary} file (its shared libraries and parameter files are not covered)"
        if sha
        else f"UNKNOWN: {eng.binary} is at {path} but its bytes cannot be read"
    )
    return ident


def _python_identity(eng: Engine) -> dict:
    from .record import package_identity

    assert eng.dist is not None
    ident = dict(package_identity(eng.dist, eng.module))
    ident["kind"] = "python"
    return ident


def identity(name: str) -> dict:
    """Everything that can be read about engine `name`'s build, for the run record. Machine-specific (a binary's
    path); `key_identity` is the part a cache key may carry."""
    eng = ENGINES.get(name)
    if eng is None:
        raise KeyError(f"unknown engine {name!r}; one of {list(known())}")
    return _binary_identity(eng) if eng.kind == "binary" else _python_identity(eng)


def key_identity(name: str) -> dict:
    """The part of engine `name`'s identity a cache key carries: what names the build, never where it sits. Two
    machines with the same build agree; one upgrade is a different key."""
    ident = identity(name)
    if ident["kind"] == "binary":
        return {"sha256": ident["sha256"], "version": ident["version"]}
    return {k: ident.get(k) for k in ("version", "commit", "dirty", "provenance")}


def identities(names) -> dict[str, dict]:
    """`{engine: identity}` for every declared engine, in name order."""
    return {n: identity(n) for n in sorted(set(names))}


def key_identities(names) -> dict[str, dict]:
    return {n: key_identity(n) for n in sorted(set(names))}


def installed(name: str) -> str | None:
    """Why engine `name` cannot run on THIS machine, or None when it can.

    A narrower question than `refusal`, and deliberately so: that one asks whether a build can be NAMED, so it
    turns down a dirty or unverified build that runs perfectly well. A palette asking "could this block run here"
    must not grey such a block, because it can; it simply could not key a cached result.
    """
    ident = identity(name)
    if ident["kind"] == "binary":
        return None if ident.get("path") else f"{ident['binary']} is not on PATH"
    return None if ident.get("version") else f"the {ENGINES[name].dist} distribution is not installed"


def unavailable(names) -> str | None:
    """Why a block declaring these engines cannot run here, naming the first that is missing, or None."""
    for name in sorted(set(names)):
        why = installed(name)
        if why:
            return f"{name} is not available here: {why}"
    return None


def refusal(names) -> str | None:
    """Why stages declaring these engines may not be reused or stored, or None. The same question
    `smeltery.reuse.refusal` asks of ferric: can this build be named?"""
    for name in sorted(set(names)):
        ident = identity(name)
        if ident["kind"] == "binary":
            if ident["path"] is None:
                return f"{name} is not installed ({ident['binary']} is not on PATH), so no stage driving it is reused"
            if not ident["sha256"]:
                return f"{name}'s build cannot be read ({ident['path']}), so no stage driving it is reused or stored"
            continue
        if not str(ident.get("provenance") or "").startswith("VERIFIED"):
            return (
                f"{name}'s build is not verified ({ident.get('provenance')}), so no stage driving it is reused "
                "or stored"
            )
        if ident.get("dirty") is not False:
            state = "dirty" if ident.get("dirty") else "of unknown cleanliness"
            return f"{name}'s build is {state}: its version does not say what was built, so no stage is reused"
        if not (ident.get("commit") or ident.get("version")):
            return f"{name}'s build names neither a commit nor a version, so no stage driving it is reused"
    return None


# ---- the guard: what is installed against what the block declares -------------------------------------------------


def check(pins: Mapping[str, str]) -> list[str]:
    """Why the installed engines are not the builds `pins` declares, one sentence each; empty when every pin holds.

    A pin is a version (`"6.7.1"`) or a build (`"sha256:<hex>"`, the strong form). What the probe survives, found by
    attacking it with stub binaries rather than assumed:

    * A build whose banner the version regex does not match comes back as the WHOLE of stdout+stderr
      ("normal termination of xtb"). That is not a version, so a pin is never judged against it: the pin is refused
      with what was read, instead of passing or reporting a mismatch against nonsense.
    * A binary that fails (`exit 1`) reports no version at all, which on its own is indistinguishable from an engine
      that is not installed. The two are refused with different sentences, read from the path rather than the string.
    * A version pin CANNOT refuse the wrong build: one version string covers every rebuild of it. A version pin that
      holds is reported as holding and nothing more; only a `sha256:` pin names a build.
    * A `sha256:` pin names the file and not the shared libraries it loads, nor its parameter files.
    """
    out = []
    for name in sorted(pins):
        want = str(pins[name])
        if name not in ENGINES:
            out.append(f"{name} is not an engine smeltery drives; one of {list(known())}")
            continue
        ident = identity(name)
        if ident["kind"] == "binary" and ident["path"] is None:
            out.append(f"{name} is declared as {want} but is not installed ({ident['binary']} is not on PATH)")
            continue
        if want.startswith(SHA_PREFIX):
            got = ident.get("sha256") if ident["kind"] == "binary" else ident.get("commit")
            field = "sha256" if ident["kind"] == "binary" else "commit"
            if not got:
                out.append(f"{name} is declared as {want} but its {field} cannot be read")
            elif got != want[len(SHA_PREFIX) :]:
                out.append(f"{name} is declared as {want} but the installed {field} is {got}")
            continue
        got = ident.get("version")
        if not got:
            out.append(f"{name} is declared as version {want} but the installed build reports no version")
        elif not _VERSION_RE.search(str(got)):
            out.append(f"{name} is declared as version {want} but the installed build reports {got!r}, not a version")
        elif str(got) != want:
            out.append(f"{name} is declared as version {want} but version {got} is installed")
    return out


def enforce(pins: Mapping[str, str] | None) -> None:
    """Refuse the run when an engine is not the build the pipeline declares. Raises `EnginePinError` naming every
    mismatch, so one run reports all of them rather than one per attempt."""
    if not pins:
        return
    problems = check(pins)
    if problems:
        raise EnginePinError("; ".join(problems))
