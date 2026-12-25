# The desktop app

A [Tauri](https://tauri.app) window that owns a local Bench server, with everything the server needs inside. For
installing and using it, see [docs/install.md](../docs/install.md). This page is for building it.

```
src-tauri/src/     the window: main.rs (window, menu, closing), runtime.rs (which Python), server.rs, pages.rs
server/serve.py    what the app's Python runs: the Bench server, or the list of engines
bundle/            building and testing the package: engines.toml (what is inside), build_runtime.py, smoke.py
```

The interface is not copied here. The window loads what the Python server serves, so there is one copy of the frontend
(`src/smeltery/bench/web/`, built from `ui/`).

## How the Python side ships

As a whole Python, not a frozen executable. `build_runtime.py` takes
[python-build-standalone](https://github.com/astral-sh/python-build-standalone), installs the Smeltery wheel and the
exact versions in `uv.lock` into it, trims what never runs, and adds upstream's xTB binary. The result is a folder that
works wherever it is copied, and the installers copy it.

Why this and not the alternatives:

- **PyInstaller and the like** collect imports by analysis. Smeltery finds its tiers and providers at run time, starts
  `python -m smeltery.cli` and `pdb2pqr30` as programs, and hashes its own source files for provenance. All three need
  a real interpreter with real files.
- **Installing on first start** makes a small download, but the first start then needs a network, a package index and
  minutes, and fails in ways a chemist cannot act on. It also means the thing on their computer was never tested.
- **conda** would add Vina on macOS, at the price of a second package manager and a second, untested, set of versions.

The cost is size: about 0.8 GB installed. Ferric's library is 0.24 GB of that.

### What each target carries

`bundle/engines.toml` is the one place that says so, and its reasons are the words the app shows. Two limits are not
ours to lift: PyPI has Vina wheels for Linux only, and ferric publishes no wheel for Intel Macs. xTB has no Windows
binary after 6.7.1; that build and 6.8.0 agree to 3e-9 Eh on the one case compared.

xTB (LGPL-3.0-or-later) and Meeko (LGPL-2.1) are included unmodified, xTB as a separate program. Every component's
licence files are in `runtime/LICENSES/`, and `runtime/manifest.json` names every version and where xTB's source is.

`tiers._xtb_env` sets `LD_LIBRARY_PATH` to an `x86_64-linux-gnu` directory whatever the system. That is a defect of its
own: harmless to the static binaries here, and `runtime.rs` names xTB's parameter files outright, but an xTB installed
by hand that needs its own shared libraries on macOS or ARM is not helped by it.

## Building

Rust 1.89 or newer, Node, [uv](https://docs.astral.sh/uv/), and on Linux the WebKitGTK packages:

```bash
sudo apt install libwebkit2gtk-4.1-dev libgtk-3-dev librsvg2-dev libayatana-appindicator3-dev patchelf \
  build-essential curl file
```

From the repository root, on the system the app is for:

```bash
(cd ui && npm ci && npm run build)
uv build --wheel
python app-tauri/bundle/build_runtime.py dist/smeltery-*.whl        # app-tauri/src-tauri/runtime/
cd app-tauri/src-tauri
npx @tauri-apps/cli@2.13.1 build --config tauri.bundled.conf.json --bundles deb   # or dmg, or nsis
python ../bundle/build_appimage.py                                                # Linux's single file
```

The results are in `src-tauri/target/release/bundle/`.

If this repo's cargo shim is on your `PATH`, it serialises heavy builds behind ferric's lock; take it off for these.

For work on the window alone, `cargo run` in `src-tauri/` is enough. Without a bundled runtime the app uses
`$SMELTERY_PYTHON`, else the checkout's `.venv`, else `python3`, and checks that Smeltery is installed there first.

## Testing

`cargo test`, and then the real thing: `python app-tauri/bundle/smoke.py PATH/TO/smeltery-app` opens the installed app
on an empty workspace, starts a small pipeline from it that goes through Ferric, MMFF94 and xTB, closes it, and
fails if a process is left behind. The `desktop` workflow does this on Linux, macOS and Windows with the installers it
has just built and installed, and keeps the installers and screenshots.

## Notes on the implementation

**Stopping.** The server ends when its standard input closes (`serve.py`). The app closes it on the way out, and the
system does if the app is killed, so no server outlives its window. This replaced SIGTERM, which Windows does not have.

**Runs outlive the server on purpose.** Each is a process of its own. Closing the window with one computing asks what to
do; `SMELTERY_APP_ON_CLOSE=keep` or `stop` answers in advance, for tests.

**Environment.** An AppImage exports `PYTHONHOME`, `PYTHONPATH` and `LD_LIBRARY_PATH` pointing inside its own mount. A
child Python inheriting them dies with `No module named 'encodings'`, so they are cleared (only the AppImage's own
entries of the last one). `SMELTERY_BENCH_*` is cleared too: a token meant for a server would lock the window out.

**Nothing in the package is written to.** Bytecode is compiled ahead and never rewritten. A signed macOS app whose files
change stops being valid.

**Accents in Windows paths.** RDKit opens files by a name in bytes, which Windows reads in the old code page of its
region, so a run could not write its poses under `C:\Users\José`. Smeltery now opens the SDF files itself (#185), but
not yet a `[bound_pose]` XYZ, and other libraries may do the same as RDKit. So `build_runtime.py` sets UTF-8 as the code
page in the bundled `python.exe`'s manifest, which reaches every library in the process (Windows 10 1903 or newer).

**One workspace, one app.** A lock file in the workspace stops a second copy from running a second server over it.

**Signing.** The macOS app is signed ad hoc, which Apple silicon requires and Gatekeeper does not accept; the Windows
installer is unsigned. Both need a certificate that belongs to a person or a company. With one, Tauri reads
`APPLE_CERTIFICATE`, `APPLE_SIGNING_IDENTITY` and the notarisation variables, and `bundle.windows.signCommand`.
