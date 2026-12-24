"""The README's quick start is run from the built wheel in CI (scripts/quickstart_smoke.py). These keep that check
from passing on nothing, and the download links on the names release.yml gives the installers."""

import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import pytest  # noqa: E402
import quickstart_smoke  # noqa: E402

README = (ROOT / "README.md").read_text(encoding="utf-8")


def test_the_quick_start_is_the_commands_a_new_reader_meets_first():
    got = quickstart_smoke.commands(README)
    assert [c[:2] for c in got] == [
        ["pip", "install"],
        ["smeltery", "bench"],
        ["smeltery", "new"],
        ["smeltery", "run"],
        ["smeltery", "run"],
        ["smeltery", "bench"],
    ]
    assert "--demo" in got[1] and "--plan" in got[3] and "--out" in got[4]


def test_it_needs_no_checkout_and_no_other_tool():
    for cmd in quickstart_smoke.commands(README):
        assert cmd[0] in ("pip", "smeltery"), cmd
        assert not any(a.startswith(("examples/", "ui/", "src/")) for a in cmd), cmd


def test_every_download_the_install_page_offers_is_one_the_release_uploads():
    page = (ROOT / "docs" / "install.md").read_text(encoding="utf-8")
    offered = set(re.findall(r"releases/latest/download/([\w.-]+)\)", page))
    release = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert len(offered) == 4
    for name in offered:
        assert name in release, f"docs/install.md links {name}, which release.yml never uploads"


def test_the_checkout_steps_are_ones_the_script_can_run():
    prepare, last = quickstart_smoke.checkout(README)
    assert any("uv sync" in x for x in prepare) and any("npm run build" in x for x in prepare)
    assert last[:4] == ["uv", "run", "smeltery", "bench"]


def test_no_two_files_are_one_file_on_a_mac_or_windows():
    """Their disks ignore case, and an import without its extension finds either: Markdown.tsx beside markdown.ts
    stopped the interface from building there."""
    try:
        out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("not a git checkout")
    files = [f.lower() for f in out.split("\0") if f]
    script = re.compile(r"\.(tsx?|jsx?|mjs)$")
    for names in (files, [script.sub("", f) for f in files if script.search(f)]):
        assert [f for f, n in Counter(names).items() if n > 1] == []
