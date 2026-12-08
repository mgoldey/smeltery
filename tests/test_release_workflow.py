"""The Releases page follows PyPI: release.yml ends by creating the tag's GitHub release.

Notes are the tag's own CHANGELOG.md section (scripts/release_notes.py) and assets the published wheel and sdist
(scripts/github_release.sh). The same notes check runs before the build, so a tag with no dated changelog section
fails before anything reaches PyPI. The tests run the real scripts: the extractor against a sample and the real
changelog, the release script against a recording `gh` stub. The workflow is read as text (not yaml), as
test_shared_workflows.py does, so the test needs no dependency the `test` job may lack. Ported from attestation's
tests/test_release_workflow.py (attestation PR #74).
"""

import importlib.util
import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
RELEASE_YML = (ROOT / ".github" / "workflows" / "release.yml").read_text()
NOTES_SCRIPT = "scripts/release_notes.py"
RELEASE_SCRIPT = "scripts/github_release.sh"


def _job(name: str) -> str:
    """The text of one top-level job of release.yml."""
    jobs = RELEASE_YML[RELEASE_YML.index("\njobs:\n") :]
    start = jobs.index(f"\n  {name}:\n")
    nxt = re.search(r"\n  [\w-]+:\n", jobs[start + 1 :])
    return jobs[start : start + 1 + nxt.start()] if nxt else jobs[start:]


def _groups(pattern: str, text: str) -> tuple[str, ...]:
    """The groups of the one place `pattern` matches in `text`."""
    found = re.findall(pattern, text, re.MULTILINE)
    assert len(found) == 1, (pattern, found)
    return found[0] if isinstance(found[0], tuple) else (found[0],)


def _release_notes():
    spec = importlib.util.spec_from_file_location("release_notes", ROOT / NOTES_SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


CHANGELOG_SAMPLE = """# Changelog

## [Unreleased]

## [0.6.0] - 2027-01-02

### Added

- smeltery thing

## [0.5.9] - 2026-12-30

## [0.5.8] - Unreleased

- pending

## [0.5.7] - 2026-12-01

Older thing.
"""


def test_release_notes_are_the_tags_own_changelog_section():
    rn = _release_notes()
    assert rn.notes("v0.6.0", CHANGELOG_SAMPLE) == "### Added\n\n- smeltery thing\n"
    assert rn.notes("v0.5.7", CHANGELOG_SAMPLE) == "Older thing.\n"


@pytest.mark.parametrize(
    ("tag", "why"),
    [
        ("v0.7.0", "0 sections"),  # no section at all
        ("v0.5.8", "not YYYY-MM-DD"),  # still Unreleased
        ("v0.5.9", "is empty"),
        ("0.6.0", "not a release tag"),
        ("v0.6", "not a release tag"),
        ("schema-v0.6.0", "not a release tag"),
    ],
)
def test_release_notes_refuse_rather_than_invent(tag, why):
    with pytest.raises(SystemExit) as e:
        _release_notes().notes(tag, CHANGELOG_SAMPLE)
    assert why in str(e.value)


def test_every_published_tag_has_notes():
    # the real file: the two versions on PyPI
    rn = _release_notes()
    text = (ROOT / "CHANGELOG.md").read_text()
    assert "migrated tiers" in rn.notes("v0.1.0", text)
    assert "First release" in rn.notes("v0.0.1", text)
    assert "## [0.0.1]" not in rn.notes("v0.1.0", text)  # stops at the next heading


def test_notes_are_checked_before_the_build():
    # a release with no dated changelog section fails BEFORE PyPI gets anything
    (pre,) = _groups(r"^      pre-build: (.*)$", _job("build"))
    assert pre.startswith(f'python3 {NOTES_SCRIPT} "$GITHUB_REF_NAME" > /dev/null && ')


def test_github_release_runs_after_publish_and_only_it_can_write():
    assert "\npermissions:\n  contents: read\n" in RELEASE_YML  # the workflow default
    job = _job("github-release")
    assert "    needs: publish\n" in job  # nothing on the page PyPI does not have
    assert "    permissions:\n      contents: write" in job
    assert "environment" not in job and "id-token" not in job  # no path to the pypi environment's OIDC identity
    assert re.search(r"uses: actions/checkout@[0-9a-f]{40} ", job)
    artifact, path = _groups(
        r"uses: actions/download-artifact@[0-9a-f]{40} .*\n\s+with:\n\s+name: (\S+)\n\s+path: (\S+)\n", job
    )
    assert (artifact,) == _groups(r"^      artifact-name: (\S+)$", _job("build"))
    assert f'run: bash {RELEASE_SCRIPT} "$GITHUB_REF_NAME" {path.rstrip("/")}\n' in job
    assert "GH_TOKEN: ${{ github.token }}" in job
    assert len(re.findall(r"^\s+contents: write", RELEASE_YML, re.MULTILINE)) == 1  # the comment aside
    assert "secrets." not in RELEASE_YML


def _fake_gh(tmp_path, *, exists: bool):
    """A `gh` that records its argv (one call per line) and answers `release view`."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    log = tmp_path / "gh.log"
    log.write_text("")
    gh = bin_dir / "gh"
    gh.write_text(
        "#!/usr/bin/env bash\n"
        f'printf "%s\\n" "$*" >> "{log}"\n'
        f'if [ "$1 $2" = "release view" ]; then exit {0 if exists else 1}; fi\n'
        'for a in "$@"; do if [ -n "${prev:-}" ]; then cp "$a" "$GH_NOTES_COPY"; prev=; fi; '
        '[ "$a" = "--notes-file" ] && prev=1; done; exit 0\n'
    )
    gh.chmod(0o755)
    return bin_dir, log


def _run_release(tmp_path, tag, *, exists=False, files=("p-1-py3-none-any.whl", "p-1.tar.gz"), **env):
    bin_dir, log = _fake_gh(tmp_path, exists=exists)
    dist = tmp_path / "dist"
    dist.mkdir(exist_ok=True)
    for name in files:
        (dist / name).write_bytes(b"")
    (dist / ".gitignore").write_text("*")
    notes_copy = tmp_path / "notes.md"
    proc = subprocess.run(
        ["bash", str(ROOT / RELEASE_SCRIPT), tag, str(dist)],
        env={
            **os.environ,
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "GH_NOTES_COPY": str(notes_copy),
            **env,
        },
        capture_output=True,
        text=True,
        check=False,
    )
    return proc, log.read_text().splitlines(), notes_copy


def test_github_release_script_creates_with_the_changelog_notes_and_published_files(tmp_path):
    proc, calls, notes = _run_release(tmp_path, "v0.1.0")
    assert proc.returncode == 0, proc.stderr
    assert calls[0] == "release view v0.1.0"
    create = calls[1]
    assert create.startswith("release create v0.1.0 ") and len(calls) == 2
    assert "p-1-py3-none-any.whl" in create and "p-1.tar.gz" in create
    assert ".gitignore" not in create  # a build marker is not a release asset
    assert "--verify-tag" in create and "--title smeltery 0.1.0" in create
    assert create.endswith("--latest=true")
    assert notes.read_text() == _release_notes().notes("v0.1.0", (ROOT / "CHANGELOG.md").read_text())


def test_an_existing_release_is_updated(tmp_path):
    proc, calls, _ = _run_release(tmp_path, "v0.1.0", exists=True)
    assert proc.returncode == 0, proc.stderr
    assert [c.split()[1] for c in calls] == ["view", "edit", "upload"]  # a re-run does not fail
    assert "--title smeltery 0.1.0" in calls[1] and "--draft=false" in calls[1]
    assert calls[2].endswith("--clobber")


def test_github_release_script_refuses_without_notes_or_files(tmp_path):
    cases = [tmp_path / name for name in ("no-section", "empty", "backfill", "not-a-tag")]
    for case in cases:
        case.mkdir()
    proc, calls, _ = _run_release(cases[0], "v9.9.9")  # no such section in the changelog
    assert proc.returncode != 0 and calls == []
    proc, calls, _ = _run_release(cases[1], "v0.1.0", files=())
    assert proc.returncode != 0 and "no wheel or sdist" in proc.stderr and calls == []
    # back-filling an older version by hand must not take Latest
    proc, calls, _ = _run_release(cases[2], "v0.0.1", RELEASE_LATEST="false")
    assert proc.returncode == 0 and calls[1].endswith("--latest=false")
    proc, calls, _ = _run_release(cases[3], "0.1.0")
    assert proc.returncode != 0 and "not a release tag" in proc.stderr and calls == []
