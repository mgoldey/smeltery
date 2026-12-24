"""Bench follows the processes it starts on systems without /proc (macOS, Windows) through psutil.

The same questions are asked of both sources. On Linux the psutil one is forced by hiding /proc, so a change that only
works with /proc fails here; the `desktop` workflow runs this file, and the task-queue contract, on real macOS and
Windows runners, where psutil is the only source."""

from __future__ import annotations

import subprocess
import sys
import time

import pytest

from smeltery.bench.adapters import task_supervisor as ts

SLEEP = "import time; time.sleep(60)"
#: a process with one child of its own, which prints when both are up
PARENT = (
    f"import subprocess, sys; p = subprocess.Popen([sys.executable, '-c', {SLEEP!r}]); "
    "print('up', flush=True); p.wait()"
)


@pytest.fixture(params=["here", "psutil"])
def source(request, monkeypatch):
    if request.param == "psutil":
        pytest.importorskip("psutil")
        monkeypatch.setattr(ts, "_HAS_PROC", False)
    return request.param


@pytest.fixture
def tree():
    p = subprocess.Popen([sys.executable, "-c", PARENT], stdout=subprocess.PIPE, text=True, **ts.DETACHED)
    assert p.stdout is not None and p.stdout.readline().strip() == "up"
    yield p
    if p.poll() is None:
        p.kill()
    p.wait()


def test_a_live_process_keeps_one_identity_and_a_dead_one_has_none(source, tree):
    first = ts.proc_identity(tree.pid)
    assert first and first == ts.proc_identity(tree.pid) and ts.same_process(tree.pid, first)
    assert not ts.same_process(tree.pid, None)
    assert ts.proc_identity(None) is None
    ts.kill_group(tree.pid)
    tree.wait()
    assert ts.proc_identity(tree.pid) is None and not ts.same_process(tree.pid, first)


def test_a_reused_pid_is_not_the_same_process(source, tree):
    """Two processes started apart have different identities, which is what makes a reused pid recognisable."""
    time.sleep(0.05)
    with subprocess.Popen([sys.executable, "-c", SLEEP]) as other:
        try:
            assert ts.proc_identity(other.pid) != ts.proc_identity(tree.pid)
        finally:
            other.kill()


def test_memory_counts_the_children(source, tree):
    kids = ts.descendants(tree.pid)
    assert kids and tree.pid not in kids
    whole, child = ts.rss_bytes(tree.pid), ts.rss_bytes(kids[-1])
    assert whole and child and whole > child > 0


def test_ending_a_task_ends_what_it_started(source, tree):
    kids = {pid: ts.proc_identity(pid) for pid in ts.descendants(tree.pid)}
    assert kids
    ts.kill_group(tree.pid)
    tree.wait()
    deadline = time.monotonic() + 10
    while any(ts.same_process(pid, who) for pid, who in kids.items()) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not any(ts.same_process(pid, who) for pid, who in kids.items())


def test_the_windows_way_of_ending_a_task_ends_the_tree(tree, monkeypatch):
    pytest.importorskip("psutil")
    monkeypatch.setattr(ts, "_WINDOWS", True)
    kids = ts.descendants(tree.pid)
    ts.kill_group(tree.pid)
    tree.wait()
    assert kids and all(ts.proc_identity(pid) is None for pid in kids)


def test_a_system_without_proc_or_psutil_says_so(monkeypatch):
    """Answering "no such process" would make Bench declare every live run lost."""
    monkeypatch.setattr(ts, "_HAS_PROC", False)
    monkeypatch.setitem(sys.modules, "psutil", None)
    with pytest.raises(RuntimeError, match="pip install psutil"):
        ts.proc_identity(1)
