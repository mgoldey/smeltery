"""The desktop app's Python half: what its server runs, and how its runtime is described.

The whole app, built, installed and used, is the `desktop` workflow's job (app-tauri/bundle/smoke.py)."""

import importlib.util
import json
import os
import socket
import subprocess
import sys
import time
import tomllib
import urllib.request
from pathlib import Path
from xml.etree import ElementTree

import pytest

ROOT = Path(__file__).resolve().parent.parent
SERVE = ROOT / "app-tauri" / "server" / "serve.py"
BUNDLE = ROOT / "app-tauri" / "bundle"


def _load(path: Path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


build_runtime = _load(BUNDLE / "build_runtime.py")
ENGINES = tomllib.loads((BUNDLE / "engines.toml").read_text(encoding="utf-8"))
TARGETS = sorted(k for k in ENGINES["extras"] if k != "all")


@pytest.mark.parametrize(
    ("package", "app"),
    [("0.2.0", "0.2.0"), ("0.1.1.dev178+g88cdbac84.d20261224", "0.1.1-178"), ("1.0.0rc2", "1.0.0-2")],
)
def test_the_app_has_the_packages_version_in_a_form_installers_accept(package, app):
    assert build_runtime.semver(package) == app


def test_every_target_has_each_engine_or_a_reason_the_person_reads():
    assert TARGETS == ["linux-x86_64", "macos-arm64", "windows-x86_64"]
    for where in TARGETS:
        assert len(ENGINES["xtb"][where]["sha256"]) == 64 and ENGINES["xtb"][where]["url"].startswith("https://")
        assert "docking" in ENGINES["extras"][where] or ENGINES["absent"][f"vina-{where}"]


def test_every_target_gets_what_a_core_stage_imports():
    """The macOS and Windows apps shipped without scipy: xTB was there, and relaxing a pose with it failed."""
    extras = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["optional-dependencies"]
    for where in TARGETS:
        names = _load(BUNDLE / "build_runtime.py").extras_for(ENGINES, where)
        assert any(req.startswith("scipy") for e in names for req in extras[e]), where


def test_the_extras_the_app_installs_exist():
    declared = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["optional-dependencies"]
    for where in TARGETS:
        assert set(build_runtime.extras_for(ENGINES, where)) <= set(declared)
    with pytest.raises(SystemExit, match="ferric publishes no wheel"):
        build_runtime.extras_for(ENGINES, "macos-x86_64")


def test_files_naming_the_build_machine_are_found(tmp_path):
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "tool").write_text("#!/home/builder/work/python\n")
    (tmp_path / "fine.txt").write_text("nothing here")
    assert build_runtime.leaks(tmp_path, Path("/home/builder/work")) == ["bin/tool"]


def test_the_engine_list_says_what_is_missing_and_why(tmp_path):
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"absent": {"vina": "no build for this system"}}))
    # An empty PATH: xtb is a separate program, and here it is not installed.
    env = {**os.environ, "PATH": str(tmp_path)}
    out = subprocess.run(
        [sys.executable, SERVE, "engines", manifest], capture_output=True, text=True, env=env, check=True
    )
    items = {i["name"]: i for i in json.loads(out.stdout)}
    assert items["Ferric"]["ready"] and items["MMFF94"]["ready"]
    assert not items["GFN2-xTB"]["ready"] and "xtb" in items["GFN2-xTB"]["detail"]
    if not items["Vina"]["ready"]:
        assert items["Vina"]["detail"] == "no build for this system"


def test_the_server_stops_when_the_app_goes_away(tmp_path):
    """The app holds the server's standard input open and closes it to stop the server; a killed app closes it too."""
    pytest.importorskip("fastapi")
    from smeltery.bench.app import WEB_DIR

    if not (WEB_DIR / "index.html").is_file():
        pytest.skip("the Bench UI is not built")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    p = subprocess.Popen([sys.executable, SERVE, "serve", str(tmp_path), str(port)], stdin=subprocess.PIPE)
    try:
        deadline = time.monotonic() + 60
        while True:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=2) as r:
                    assert r.status == 200
                break
            except OSError:
                assert p.poll() is None and time.monotonic() < deadline, "the server never came up"
                time.sleep(0.2)
        assert p.stdin is not None
        p.stdin.close()
        assert p.wait(20) == 0
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()


def test_the_installers_ask_nobody_to_accept_a_licence():
    """MIT needs no agreement. With `licenseFile` set, the Mac disk image will not open until one is given."""
    conf = json.loads((ROOT / "app-tauri" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
    assert "licenseFile" not in conf["bundle"]


def test_every_icon_the_installers_name_is_there():
    """Windows cannot build without its .ico, and only a Windows build says so."""
    src = ROOT / "app-tauri" / "src-tauri"
    icons = json.loads((src / "tauri.conf.json").read_text(encoding="utf-8"))["bundle"]["icon"]
    assert {".ico", ".icns", ".png"} <= {Path(i).suffix for i in icons}
    assert [i for i in icons if not (src / i).is_file()] == []


def test_the_windows_python_is_told_to_use_utf8_without_moving_a_byte():
    """Without it RDKit cannot open a file under a folder with an accent in its name, as many people's home is."""
    with_utf8 = _load(BUNDLE / "build_runtime.py").with_utf8_code_page
    manifest = b"""<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">
  <trustInfo xmlns="urn:schemas-microsoft-com:asm.v3">
    <security>
      <requestedPrivileges>
        <requestedExecutionLevel level="asInvoker" uiAccess="false"/>
      </requestedPrivileges>
    </security>
  </trustInfo>
  <compatibility xmlns="urn:schemas-microsoft-com:compatibility.v1">
    <application>
      <supportedOS Id="{4a2f28e3-53b9-4441-ba9c-d69d4a4a6e38}"/>
      <supportedOS Id="{1f676c76-80e1-4239-95bb-83d0f6d0da78}"/>
      <supportedOS Id="{8e0f7a12-bfb3-4fe8-b9a5-48fd50a15a9a}"/>
    </application>
  </compatibility>
  <application xmlns="urn:schemas-microsoft-com:asm.v3">
    <windowsSettings>
      <longPathAware xmlns="http://schemas.microsoft.com/SMI/2016/WindowsSettings">true</longPathAware>
    </windowsSettings>
  </application>
  <dependency>
    <dependentAssembly>
      <assemblyIdentity type="win32" name="Microsoft.Windows.Common-Controls" version="6.0.0.0" />
    </dependentAssembly>
  </dependency>
</assembly>"""
    exe = b"MZ\x00before" + manifest + b"after\x00"
    new = with_utf8(exe)
    assert len(new) == len(exe) and new.startswith(b"MZ\x00before<assembly ") and new.endswith(b"</assembly>after\x00")
    root = ElementTree.fromstring(new[new.index(b"<assembly") : new.index(b"</assembly>") + 11])
    settings = "{http://schemas.microsoft.com/SMI/20%s/WindowsSettings}%s"
    assert root.findtext(f".//{settings % (19, 'activeCodePage')}") == "UTF-8"
    assert root.findtext(f".//{settings % (16, 'longPathAware')}") == "true"
    assert with_utf8(new) == new
