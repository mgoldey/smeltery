"""Which of smeltery's source files a computation ran, so a stored result is keyed by that code and nothing else.

`trace()` records every smeltery source file whose functions run while it is open (Python 3.12 `sys.monitoring`,
one event per code object, so the cost is one callback per function, not per line). `manifest(files)` turns that
set into `{relative path: sha256 of the file's bytes}`, adding the smeltery modules each of those files imports
directly: a constant read from a module whose functions never run (a basis name, a convergence threshold) is still
in the manifest. `matches(manifest)` says whether the files on disk are still those bytes.

What this covers and what it does not:
* Covered: an edit to any file that ran, or that a file that ran imports by name. An edit anywhere else in the
  package (a CLI flag, a GUI view, a new module) leaves the manifest unchanged.
* Not covered, by design: code outside smeltery. The stage key carries ferric's build, Python, numpy and RDKit
  (`smeltery.reuse.base_identity`).
* Not covered: code reached only through a module two imports away whose functions never run (a constant
  re-exported through a chain). One hop is the line drawn; the module that defines a constant used directly is
  imported directly in this codebase.

When `sys.monitoring` has no free tool slot (a profiler and a coverage tool both attached), `trace()` falls back to
every source file of the package: the old whole-package identity, never a partial one.

**Concurrency.** Traces are per thread, because Temporal runs stage activities concurrently
(`asyncio.to_thread`) and two open traces used to share one list, so each recorded what the other ran. A file that
runs in a thread holding no trace of its own (a worker pool a traced computation started) is recorded into EVERY
open trace: over-recording keeps a manifest a superset of what the computation depended on, which costs a reuse and
never serves a stale one. `sys.monitoring.DISABLE` silences a code object for the whole process, so a package file
is disabled only once every open trace has seen it; while traces are open in several threads the callback keeps
reporting (one lock per package call, instead of one per code object).
"""

from __future__ import annotations

import ast
import contextlib
import functools
import hashlib
import os
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent
_ROOT_STR = str(ROOT) + os.sep
_TOOL_NAME = "smeltery-code-trace"
#: This thread's open traces, innermost last. Never shared: see "Concurrency" above.
_local = threading.local()
#: Guards `_open`, `_all_active` and `_tool_id`; reentrant because the callback may fire under it.
_lock = threading.RLock()
#: Every open trace's set, in no order: what a thread with no trace of its own records into.
_all_active: list[set[str]] = []
_tool_id: int | None = None


def _all_files() -> set[str]:
    return {str(p) for p in ROOT.rglob("*.py") if "__pycache__" not in p.parts}


def _mine() -> list[set[str]]:
    sets = getattr(_local, "active", None)
    if sets is None:
        sets = _local.active = []
    return sets


def _on_start(code, _offset):
    f = code.co_filename
    if not f.startswith(_ROOT_STR):
        return sys.monitoring.DISABLE  # outside the package: never recorded, by any trace, ever
    with _lock:
        mine = getattr(_local, "active", None) or ()
        for s in mine or _all_active:  # a thread with no trace of its own feeds every open trace
            s.add(f)
        # Disabling is process-wide, so it is safe only once every open trace holds this file. A trace opened
        # later re-arms the code object itself (`restart_events` below).
        if not mine or len(mine) == len(_all_active):
            return sys.monitoring.DISABLE
    return None


def _claim() -> int | None:
    global _tool_id
    with _lock:
        if _tool_id is not None:
            return _tool_id
        mon = getattr(sys, "monitoring", None)
        if mon is None:  # pragma: no cover - Python < 3.12
            return None
        for tid in (5, 4, 3, 2):  # 5 is the last free id; 0-1 are the debugger/coverage ids by convention
            if mon.get_tool(tid) is None:
                mon.use_tool_id(tid, _TOOL_NAME)
                mon.register_callback(tid, mon.events.PY_START, _on_start)
                _tool_id = tid
                return tid
        return None


@contextlib.contextmanager
def trace():
    """Yield the set of smeltery source files (absolute paths) whose functions ran inside the block, in THIS thread
    (and in any thread holding no trace of its own). Nested traces each see everything that ran inside them."""
    files: set[str] = set()
    tid = _claim()
    if tid is None:
        files.update(_all_files())
        yield files
        return
    mon = sys.monitoring
    mine = _mine()
    with _lock:
        mine.append(files)
        _all_active.append(files)
        if len(_all_active) == 1:
            mon.set_events(tid, mon.events.PY_START)
        mon.restart_events()  # code objects disabled by an earlier trace report again
    try:
        yield files
    finally:
        with _lock:
            mine.remove(files)
            _all_active.remove(files)
            if not _all_active:
                mon.set_events(tid, mon.events.NO_EVENTS)


@functools.lru_cache(maxsize=None)
def _direct_imports(path: str, mtime_ns: int) -> frozenset[str]:
    """The smeltery source files `path` imports by name, anywhere in it (lazy imports included)."""
    p = Path(path)
    try:
        tree = ast.parse(p.read_bytes())
    except (OSError, SyntaxError):
        return frozenset()
    pkg = list(p.resolve().relative_to(ROOT).parent.parts)
    found: set[str] = set()

    def add(parts: list[str]) -> None:
        for cand in (ROOT.joinpath(*parts).with_suffix(".py") if parts else None, ROOT.joinpath(*parts, "__init__.py")):
            if cand is not None and cand.is_file():
                found.add(str(cand))
                return

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level:
                base = pkg[: len(pkg) - (node.level - 1)] if node.level > 1 else pkg
                parts = base + (node.module.split(".") if node.module else [])
            elif node.module and node.module.split(".")[0] == "smeltery":
                parts = node.module.split(".")[1:]
            else:
                continue
            add(parts)
            for alias in node.names:  # `from . import excited_methods` names a module
                add([*parts, alias.name])
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] == "smeltery":
                    add(alias.name.split(".")[1:])
    return frozenset(found)


@functools.lru_cache(maxsize=None)
def _file_sha(path: str, mtime_ns: int, size: int) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _stat(path: str) -> tuple[int, int] | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def file_sha(path: str) -> str | None:
    st = _stat(path)
    return None if st is None else _file_sha(path, *st)


def manifest(files: set[str]) -> dict[str, str]:
    """`{path relative to the package: sha256}` of `files` and the smeltery modules each imports directly."""
    closed = set(files)
    for f in files:
        st = _stat(f)
        if st is not None:
            closed |= _direct_imports(f, st[0])
    out = {}
    for f in sorted(closed):
        digest = file_sha(f)
        if digest is not None:
            out[Path(f).relative_to(ROOT).as_posix()] = digest
    return out


def whole_package() -> dict[str, str]:
    """`manifest` of every source file of the package: the whole-package identity, under which an entry is reusable
    exactly while nothing in smeltery changes. What an entry adopted from the old key gets (`reuse.adopt_stages`):
    as strong as the entry it came from, and no stronger."""
    return manifest(_all_files())


def manifest_or_whole(files: set[str] | None) -> dict[str, str]:
    """`manifest(files)`, or the whole package when nothing of smeltery was recorded.

    An EMPTY manifest constrains nothing -- `matches({})` is true however the package changes -- so an entry stored
    with one would be served forever. That cannot happen for a real measurement, which runs smeltery code by
    definition, and it must not be a silent hole for anything that does not: the same rule as a missing tool slot,
    the whole-package identity rather than a partial one.
    """
    got = manifest(files) if files else {}
    return got or whole_package()


def matches(stored: dict[str, str]) -> bool:
    """True when every file of a stored manifest is on disk with the same bytes."""
    return all(file_sha(str(ROOT / rel)) == digest for rel, digest in stored.items())
