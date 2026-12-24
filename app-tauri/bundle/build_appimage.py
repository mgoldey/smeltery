#!/usr/bin/env python3
"""Build the AppImage: the single-file Linux app.

    python app-tauri/bundle/build_appimage.py            # after build_runtime.py

Tauri builds AppImages with linuxdeploy, which walks every library in the image, copies in what each one links to, and
rewrites their search paths. That is right for the window and wrong for the runtime: the Python wheels carry their own
libraries under names found nowhere else, so linuxdeploy stops on them. So Tauri builds the window alone, the runtime is
put beside it untouched, and the image is packed again with the same tool.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src-tauri"
BUNDLE = SRC / "target" / "release" / "bundle" / "appimage"
CLI = os.environ.get("TAURI_CLI", "@tauri-apps/cli@2.13.1")


def main() -> int:
    overlay = json.loads((SRC / "tauri.bundled.conf.json").read_text(encoding="utf-8"))
    # What an earlier build left would be packed as it is, runtime and all: Tauri adds to these and removes nothing.
    for old in [BUNDLE.with_name("appimage_deb"), *BUNDLE.glob("*.AppDir"), *BUNDLE.glob("*.AppImage")]:
        if old.exists():
            shutil.rmtree(old) if old.is_dir() else old.unlink()
    # APPIMAGE_EXTRACT_AND_RUN: the tools are AppImages themselves, and build machines often have no FUSE.
    env = {**os.environ, "APPIMAGE_EXTRACT_AND_RUN": "1", "NO_STRIP": "true"}
    version = json.dumps({"version": overlay["version"]})
    subprocess.run(
        ["npx", "--yes", CLI, "build", "--config", version, "--bundles", "appimage"], cwd=SRC, env=env, check=True
    )
    (appdir,), (image,) = BUNDLE.glob("*.AppDir"), BUNDLE.glob("*.AppImage")
    shutil.copytree(SRC / "runtime", appdir / "usr" / "lib" / "Smeltery" / "runtime")
    image.unlink()
    packer = BUNDLE / "tools" / "linuxdeploy-plugin-appimage.AppImage"
    env |= {"LDAI_OUTPUT": str(image), "OUTPUT": str(image), "ARCH": "x86_64"}
    subprocess.run(
        [str(packer), "--appimage-extract-and-run", "--appdir", str(appdir)], cwd=BUNDLE, env=env, check=True
    )
    print(f"{image}: {image.stat().st_size / 1e6:.0f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
