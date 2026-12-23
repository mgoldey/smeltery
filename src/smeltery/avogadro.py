"""Integration with Avogadro 2 for visualizing and editing smeltery runs.

Avogadro 2 is a desktop molecular editor/viewer. This module is the round trip to it:

1. **Out.** Export a finished run's geometry (receptor + per-candidate pose SDFs) into one directory
   Avogadro can open, with a short index file and a manifest (`MANIFEST`) saying which candidate and
   which SMILES each file holds.
2. **Launch.** Start Avogadro 2 on that directory/file. Avogadro is discovered via ``PATH`` first, then
   the Flatpak install used on this machine.
3. **Back.** ``smeltery avogadro import FILE... --into PIPELINE`` turns a molecule the chemist edited and
   saved into a candidate of a pipeline, **with the geometry they drew** -- see
   `smeltery.avogadro_edits` for how a hand-drawn conformer is put into smeltery's atom order, and
   `import_edits` below for what it does to the pipeline.

No Avogadro library is required: the integration is file-based, so it works with any
Avogadro 2 build that can read and write SDF or Chemical JSON.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

#: The export's machine-readable index: which candidate, which SMILES and which digest each file holds.
MANIFEST = "smeltery-avogadro.json"

#: Where `import` writes the geometry of imported candidates, relative to the pipeline folder.
DEFAULT_GEOMETRY = "avogadro-edits.sdf"


def avogadro_command(path: str | Path | None = None) -> list[str]:
    """The command to launch Avogadro 2, optionally opening ``path``."""
    if shutil.which("avogadro2"):
        cmd = ["avogadro2"]
    elif shutil.which("flatpak"):
        try:
            subprocess.run(
                ["flatpak", "info", "org.openchemistry.Avogadro2"],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception as e:
            raise FileNotFoundError("Avogadro 2 Flatpak (org.openchemistry.Avogadro2) is not installed") from e
        cmd = ["flatpak", "run", "org.openchemistry.Avogadro2"]
    else:
        raise FileNotFoundError("Avogadro 2 not found (no 'avogadro2' on PATH and no 'flatpak')")
    if path is not None:
        cmd.append(str(path))
    return cmd


def launch_avogadro(path: str | Path | None = None) -> subprocess.Popen:
    """Launch Avogadro 2 without blocking. Returns the Popen handle."""
    cmd = avogadro_command(path)
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    return proc


def export_run(run, dest: str | Path) -> Path:
    """Copy a run's receptor and pose SDFs into ``dest``. Returns ``dest``."""
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    from smeltery.run_outputs import pose_file_name  # lazy: it imports RDKit, and the dashboard imports this module
    from smeltery.run_view import pose_sdf, receptor_pdb

    out_dir = Path(run.out_dir)
    results = run.record["results"]

    receptor = results.get("receptor")
    if isinstance(receptor, dict):
        (dest / "receptor.pdb").write_text(receptor_pdb(run) or "")
    elif isinstance(receptor, str) and (out_dir / receptor).exists():  # an older record: a bare path
        (dest / "receptor.pdb").write_bytes((out_dir / receptor).read_bytes())

    for name, entry in (results.get("poses") or {}).items():
        if isinstance(entry, dict):
            (dest / pose_file_name(name)).write_text(pose_sdf(run, name))
        elif (out_dir / entry).exists():  # an older record: a bare path
            (dest / pose_file_name(name)).write_bytes((out_dir / entry).read_bytes())

    # field charges as a simple XYZ (Avogadro can open it; charges in the comment line)
    field = results.get("field")
    if field:
        lines = [str(len(field)), "smeltery pocket field charges (charges are in the run record; positions only here)"]
        for _q, x, y, z in field:
            # Avogadro needs an element; use a dummy 'X' with the charge in the name is not
            # ideal, but keeps the file openable. The provenance JSON is authoritative.
            lines.append(f"X {x:.6f} {y:.6f} {z:.6f}")
        (dest / "field.xyz").write_text("\n".join(lines) + "\n")

    # The manifest is what `import` reads to know which candidate a saved file was edited from, and what the
    # pipeline already holds. The README is the same facts for the person.
    (dest / MANIFEST).write_text(
        json.dumps(
            {
                "smeltery_avogadro_export": 1,
                "campaign": run.campaign,
                "parent": run.parent,
                "candidates": dict(run.candidates),
                "poses": {
                    name: {"file": pose_file_name(name), "smiles": run.candidates.get(name)}
                    for name in (results.get("poses") or {})
                },
                "receptor": "receptor.pdb" if (dest / "receptor.pdb").exists() else None,
            },
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )

    index = dest / "README.txt"
    index.write_text(
        f"smeltery run: {run.campaign}\n"
        f"parent: {run.parent}\n"
        f"candidates: {', '.join(run.candidates)}\n"
        f"survivors: {run.survivors}\n"
        f"unranked: {run.unranked}\n"
        "\nOpen any .sdf / .pdb / .xyz in this directory with Avogadro 2.\n"
        "\nEdited a molecule and want to screen it? Save it here (cjson or SDF, with its hydrogens), then:\n"
        "    smeltery avogadro import YOUR-FILE --into PATH/TO/pipeline.toml\n"
        "That adds it as a candidate with the geometry you drew. Add --given-poses to make the pipeline use\n"
        "that geometry instead of embedding the SMILES again; `smeltery avogadro import --help` says what\n"
        "that changes about the measurement.\n"
    )
    return dest


def _pipeline_file(into: Path) -> Path:
    """The config file of a pipeline given as a folder or as the file itself."""
    from .avogadro_edits import EditRefused

    if into.is_file():
        return into
    for name in ("pipeline.toml", "config.toml"):  # a pipeline folder, or a Bench workspace pipeline
        if (into / name).is_file():
            return into / name
    raise EditRefused(f"--into {into}: no pipeline.toml or config.toml there")


def _named(edits: list, existing: dict[str, str], names: list[str]) -> tuple[dict[str, str], dict[str, object]]:
    """({new name: SMILES}, {new name: the Edited it came from}), refusing a duplicate rather than renaming it.

    A name comes from `--name` in order, else the record's own title, else the candidate it was edited from with
    `-edit` after it, else `edit_<record>`. The duplicate rule is `smeltery.bench.ligand_io.accept`: the one rule
    Bench's own CSV/SDF import uses, so a molecule refused there is refused here for the same reason.
    """
    from .avogadro_edits import EditRefused
    from .bench.ligand_io import Row, accept

    if len(names) > len(edits):
        raise EditRefused(f"{len(names)} --name given for {len(edits)} molecule(s)")
    rows, by_row = [], {}
    for k, e in enumerate(edits):
        if k < len(names):
            name = names[k]
        elif e.title:
            name = e.title
        elif e.derived_from:
            name = f"{e.derived_from}-edit"
        else:
            name = f"edit_{e.record}"
        rows.append(Row(row=k + 1, name=name, smiles=e.smiles))
        by_row[k + 1] = e
    new, rejected = accept(rows, [], existing)
    if rejected:
        lines = "\n".join(f"  {r.input or 'record'}: {r.reason}" for r in rejected)
        raise EditRefused(f"nothing was imported; {len(rejected)} molecule(s) refused:\n{lines}")
    # `accept` keeps input order, so the k-th accepted name belongs to the k-th row.
    return new, {name: by_row[row.row] for name, row in zip(new, rows, strict=True)}


def _existing_geometry(candidates: dict[str, str], poses_from: str | None, seed: int) -> dict[str, object]:
    """{name: (coords, provenance)} for candidates that have no hand edit, so `[given_poses]` has a record for
    every one of them.

    From `--poses-from RUN` it is pose 0 of that run -- the conformer the run actually scored, already in
    smeltery's atom order. Without it, a seeded ETKDG embedding, which is a *fresh* conformer and is marked as
    one in the record: it is not what any run measured.
    """
    from rdkit import Chem
    from rdkit.Chem import AllChem

    from .avogadro_edits import EditRefused
    from .gates import mol_with_h

    out: dict[str, object] = {}
    run_poses: dict[str, str] = {}
    if poses_from:
        from .run_view import load_run, pose_sdf

        run = load_run(poses_from)
        for name in candidates:
            try:
                run_poses[name] = pose_sdf(run, name)
            except KeyError:
                pass  # a candidate the run has no poses for falls through to an embedding
    for name, smiles in candidates.items():
        want = mol_with_h(smiles)
        symbols = tuple(a.GetSymbol() for a in want.GetAtoms())
        text = run_poses.get(name)
        if text is not None:
            supplier = Chem.SDMolSupplier()
            supplier.SetData(text, removeHs=False, sanitize=True)
            mol = next(iter(supplier), None)
            if mol is None or mol.GetNumConformers() == 0:
                raise EditRefused(f"{name}: pose 0 of {poses_from} could not be read")
            got = tuple(a.GetSymbol() for a in mol.GetAtoms())
            if got != symbols:
                raise EditRefused(
                    f"{name}: pose 0 of {poses_from} is {''.join(got)}, not the SMILES-with-hydrogens order "
                    f"{''.join(symbols)}"
                )
            out[name] = (
                mol.GetConformer().GetPositions(),
                {"smeltery_geometry_source": f"run-pose-0:{Path(poses_from).name}"},
            )
            continue
        if AllChem.EmbedMolecule(want, randomSeed=seed) != 0:
            raise EditRefused(f"{name}: RDKit could not embed a conformer for {smiles!r} at seed {seed}")
        out[name] = (
            want.GetConformer().GetPositions(),
            {"smeltery_geometry_source": f"etkdg:seed={seed}"},
        )
    return out


def import_edits(
    files: list[str | Path],
    into: str | Path,
    *,
    names: list[str] = (),
    geometry: str | Path | None = None,
    given_poses: bool = False,
    poses_from: str | None = None,
    seed: int = 7,
) -> tuple[Path, Path, dict[str, str], list[str]]:
    """Add molecules edited in Avogadro to the pipeline `into`. Returns (config file, geometry SDF, {name: SMILES},
    what changed).

    The geometry SDF always gets the drawn conformer, in smeltery's atom order and with its provenance (see
    `smeltery.avogadro_edits`). What the pipeline does with it is the caller's choice, and the two choices measure
    different things:

    * **Without `given_poses`** the candidate joins `[candidates]` and nothing else changes. The pipeline's own
      pose stage runs as before -- `[poses]` copies the parent's core onto the analogue -- so the run does **not**
      use the drawn conformer. The file is written anyway, because it is the record of what was drawn.
    * **With `given_poses`** the pipeline is switched to `[given_poses]`, which takes each candidate's own
      conformer. That is the only way the hand edit reaches the SCF, and it needs a record for *every* candidate,
      so the ones with no edit are filled from `--poses-from RUN` (pose 0) or a seeded embedding. It also changes
      the quantity: `docs/tiers/given_poses.md` is explicit that a shared-rigid-motion ddE is not comparable with
      a core-copied one, which is why this is never done silently.

    Nothing is written until every file has been read and every name accepted, and a pipeline that stops
    checking (`load_config`) is restored to what it was.
    """
    from .avogadro_edits import (
        EditRefused,
        provenance_of,
        read_edits,
        record_for,
        write_geometry_sdf,
    )
    from .config import ConfigError, load_config
    from .config_text import apply, set_value

    path = _pipeline_file(Path(into))
    original = path.read_text(encoding="utf-8")
    cfg = tomllib.loads(original)
    existing = dict(cfg.get("candidates") or {})
    if not existing:
        raise EditRefused(f"{path}: no [candidates] to add to")

    edits = [e for f in files for e in read_edits(f)]
    new, source_of = _named(edits, existing, list(names))

    geometry_path = Path(geometry) if geometry else (path.parent / DEFAULT_GEOMETRY)
    records, did = [], [f"{len(new)} candidate(s) from {len(files)} file(s)"]
    for name, smiles in new.items():
        e = source_of[name]
        records.append(record_for(name, smiles, e.coords_ang, provenance=provenance_of(e, name=name)))
        did.append(f"added {name} = {smiles}  (drawn in {e.source.name}, record {e.record})")
        did.extend(f"    note: {n}" for n in e.notes)

    if given_poses:
        # The tier's own exclusions (`methods.given_poses._validate`) are checked by `load_config` below; these two
        # are named here so the refusal can say what switching would cost, which a ConfigError cannot.
        for other in ("docking", "bound_pose"):
            if other in cfg:
                raise EditRefused(
                    f"--given-poses cannot be set beside [{other}]: [given_poses] gives every candidate's poses "
                    f"and [{other}] gives the parent's, and smeltery keeps one. Remove [{other}] from {path.name} "
                    "first, and know that the ddE you then measure is not comparable with the one you have."
                )
        filled = _existing_geometry(existing, poses_from, seed)
        for name, (coords, prov) in filled.items():
            records.insert(0, record_for(name, existing[name], coords, provenance=prov))
        did.append(
            f"geometry for the {len(filled)} candidate(s) already there, from "
            + (f"pose 0 of {poses_from}" if poses_from else f"a seeded ETKDG embedding (seed {seed})")
        )

    merged = tomllib.loads(original)
    merged["candidates"] = {**existing, **new}
    text = apply(original, merged)
    if given_poses:
        try:
            relative = geometry_path.resolve().relative_to(path.parent.resolve()).as_posix()
        except ValueError:
            relative = str(geometry_path.resolve())
        text = set_value(text, "given_poses.file", relative)
        text = set_value(text, "given_poses.seed", seed)
        did.append(f"set [given_poses] file = {relative!r}, seed = {seed}")

    write_geometry_sdf(geometry_path, records)
    path.write_text(text, encoding="utf-8")
    try:
        load_config(path)
    except ConfigError as e:
        path.write_text(original, encoding="utf-8")
        geometry_path.unlink(missing_ok=True)
        raise EditRefused(f"the pipeline would not check, so nothing was changed: {e}") from None
    return path, geometry_path, new, did


def import_main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="smeltery avogadro import",
        description=(
            "Add molecules edited in Avogadro 2 to a pipeline, with the geometry you drew. Reads .sdf, .mol and "
            "the .cjson Avogadro saves by default; an .xyz has no bonds, so it has no SMILES and is refused."
        ),
        epilog=(
            "Without --given-poses the candidate is added and the pipeline's own pose stage still runs, so the "
            "run does NOT use your conformer (the file is still written, as the record of what you drew). With "
            "--given-poses the pipeline uses each candidate's own conformer -- the only way your edit reaches "
            "the SCF -- which needs a geometry for every candidate and changes the measured quantity: a "
            "shared-rigid-motion ddE is not comparable with a core-copied one (docs/tiers/given_poses.md)."
        ),
    )
    ap.add_argument("files", nargs="+", help="what Avogadro saved (.sdf, .mol, .cjson)")
    ap.add_argument("--into", required=True, help="the pipeline to add to: its folder or its .toml")
    ap.add_argument(
        "--name", action="append", default=[], help="name the candidates, in file order (default: the record title)"
    )
    ap.add_argument("--geometry", default=None, help=f"the geometry SDF to write (default: INTO/{DEFAULT_GEOMETRY})")
    ap.add_argument(
        "--given-poses", action="store_true", help="switch the pipeline to [given_poses] so the run uses the geometry"
    )
    ap.add_argument("--poses-from", default=None, help="with --given-poses: a run whose pose 0 fills the rest")
    ap.add_argument("--seed", type=int, default=7, help="[given_poses] seed, and the embedding seed (default 7)")
    a = ap.parse_args(argv)

    from .avogadro_edits import EditRefused

    try:
        path, geometry, new, did = import_edits(
            a.files,
            a.into,
            names=a.name,
            geometry=a.geometry,
            given_poses=a.given_poses,
            poses_from=a.poses_from,
            seed=a.seed,
        )
    except EditRefused as e:
        print(f"smeltery avogadro import: {e}", file=sys.stderr)
        return 2
    print(f"wrote {path}")
    print(f"      {geometry}")
    for d in did:
        print(f"  {d}")
    if not a.given_poses:
        print(
            "\nThe geometry you drew is in that SDF but this pipeline will not use it: its own pose stage runs "
            "instead.\nTo screen the conformer you drew, import with --given-poses."
        )
    print(f"\ncheck it: smeltery run {path} --plan")
    print(f"run it:   smeltery run {path} --out {path.parent / 'run'}")
    return 0


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv and argv[0] == "import" and not Path(argv[0]).exists():
        return import_main(argv[1:])
    ap = argparse.ArgumentParser(
        prog="smeltery avogadro",
        description="Export a run and open it in Avogadro 2.",
        epilog="To bring a molecule you edited there back as a candidate: smeltery avogadro import --help",
    )
    ap.add_argument("out", help="run OUT directory or run-*.json")
    ap.add_argument("--dest", default=None, help="export directory (default: OUT/avogadro)")
    ap.add_argument("--no-launch", action="store_true", help="export only, do not launch Avogadro 2")
    ap.add_argument("--path", default=None, help="specific file to open (default: first pose SDF)")
    args = ap.parse_args(argv)

    from smeltery.run_tools import run_dir
    from smeltery.run_view import load_run

    run = load_run(args.out)
    out_dir = run_dir(args.out)
    dest = Path(args.dest) if args.dest else (out_dir / "avogadro")
    export_run(run, dest)
    print(f"exported to {dest}")

    if args.no_launch:
        return 0
    target = args.path
    if target is None:
        sdf = sorted(dest.glob("*.sdf"))
        target = sdf[0] if sdf else (dest / "receptor.pdb" if (dest / "receptor.pdb").exists() else None)
    if target is None:
        print("nothing to open", file=sys.stderr)
        return 1
    try:
        launch_avogadro(target)
    except FileNotFoundError as e:
        print(str(e), file=sys.stderr)
        return 2
    print(f"launched Avogadro 2 on {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
