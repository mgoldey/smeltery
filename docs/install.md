# Installing Smeltery

Two ways in. The app needs nothing on your computer first. The Python package is for a terminal, a server, a notebook,
or a system the app is not built for.

## The app

| Your computer | Download | Then |
|---|---|---|
| Windows 10 or 11 (64-bit) | [Smeltery-windows-x86_64-setup.exe](https://github.com/mgoldey/smeltery/releases/latest/download/Smeltery-windows-x86_64-setup.exe) | run it; it installs for you only, with no administrator password |
| Mac with Apple silicon (M1 or later), macOS 12 or newer | [Smeltery-macos-arm64.dmg](https://github.com/mgoldey/smeltery/releases/latest/download/Smeltery-macos-arm64.dmg) | open it and drag Smeltery to Applications |
| Ubuntu 22.04 or newer, Debian 12 or newer | [Smeltery-linux-x86_64.deb](https://github.com/mgoldey/smeltery/releases/latest/download/Smeltery-linux-x86_64.deb) | `sudo apt install ./Smeltery-linux-x86_64.deb` |
| Other 64-bit Linux | [Smeltery-linux-x86_64.AppImage](https://github.com/mgoldey/smeltery/releases/latest/download/Smeltery-linux-x86_64.AppImage) | `chmod +x` it and run it |

It opens on a finished example run, so there is something to read before you compute anything. It is a large download,
because it carries its own Python and the quantum chemistry engine. After that it needs a network only to fetch a protein
structure by its id. Everything runs, and stays, on your computer.

### The first time you open it

The app is not signed with a paid developer certificate yet, so Windows and macOS stop you once.

- **Windows** says "Windows protected your PC". Choose **More info**, then **Run anyway**.
- **macOS** says Apple could not verify it. Choose **Done**, open **System Settings**, **Privacy & Security**, scroll
  to the message about Smeltery and choose **Open Anyway**.

Each release has the installers' checksums in `SHA256SUMS`, if you want to compare what you downloaded.

### What it can run

| | Linux | macOS | Windows |
|---|---|---|---|
| Ferric (quantum chemistry), MMFF94, PoseBusters, PDB2PQR | included | included | included |
| GFN2-xTB | included (6.8.0) | included (6.8.0) | included (6.7.1) |
| Vina docking | included | **not available** | **not available** |

Vina publishes a build Smeltery can load for Linux only. On the other two, start from poses you have
(`[bound_pose]`, `[given_poses]`) or from generated conformers, or do the docking stage on Linux and open the run
anywhere. The app says this itself on its first start, and any time under **Help, What this install can run**. A
finished run opens on every system, whatever made it.

### Where your work is

In one folder, shown on the starting screen and under **File, Open workspace folder**: `.local/share/smeltery/bench` in
your home folder on all three systems, the same folder `smeltery bench` uses. To keep it elsewhere, set
`SMELTERY_BENCH_ROOT`. Updating or removing the app leaves it alone; deleting it is up to you.

If you close the window while something is computing, the app asks whether to let it carry on or stop it. (The AppImage
can only stop it: its files are there only while it is open.) Quitting from the Mac's Dock does not ask, and the run
carries on.

### If it does not start

The window shows what went wrong, and **File, Show log** has the rest (`.smeltery/bench/app.log` in the workspace).
"Smeltery is already open" means another copy is using the same workspace.

There is no app for Macs with an Intel processor or for ARM Linux and Windows: Ferric is not published for them.

## With Python

Python 3.11 or 3.12, on 64-bit Linux, Windows, or a Mac with Apple silicon.

```bash
pip install 'smeltery[bench]'
smeltery bench --demo --open
```

Or, with [uv](https://docs.astral.sh/uv/), without installing anything:

```bash
uvx --python 3.12 --from 'smeltery[bench]' smeltery bench --demo --open
```

Extras add what a stage needs: `docking` (Vina, Linux only) and `posebusters`. The `xtb` program is separate: install
[xTB](https://github.com/grimme-lab/xtb/releases) and put it on `PATH`. A run that needs something you do not have
stops before it computes and names it.

On Windows, keep your pipelines and runs in a folder whose whole path has no accented letters: one of the libraries
cannot open files there. The app does not have this limit.

To work on Smeltery itself, see the [README](../README.md#from-a-checkout).
