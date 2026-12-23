"""Read a molecule back from Avogadro 2 and make it a smeltery candidate, geometry and all.

`smeltery.avogadro` sends a finished run OUT to Avogadro: receptor, one pose SDF per candidate, a README. This
module is the way back. A chemist opens a pose, edits the molecule -- adds a substituent, deletes a linker atom,
drags a torsion -- saves it, and `smeltery avogadro import` turns that file into a candidate of a pipeline with
**the geometry they drew**, not a fresh embedding of its SMILES.

## What has to be true for a hand-drawn geometry to survive

smeltery keeps every pose in **one** atom order: `Chem.AddHs(Chem.MolFromSmiles(smiles))`
(`smeltery.gates.mol_with_h`), heavy atoms first in SMILES order, then hydrogens. `[given_poses]`
(`smeltery.methods.given_poses`) is the one pose stage that takes a supplied conformer, and it **checks** that
order rather than assuming it: a permuted record would pair the wrong atoms, so it raises.

Avogadro writes atoms in its own order -- the order they were built or read in -- and a new substituent lands
wherever the editor put it. So the geometry cannot simply be copied across. This module maps it:

1. Read the file (SDF/MOL, or the Chemical JSON Avogadro saves by default) with its bonds, so there is a
   molecule and not just a point cloud.
2. Add any hydrogen the editor left implicit, at RDKit's standard geometry, and say so.
3. Take stereochemistry **from the 3-D coordinates**, so the SMILES describes the molecule as drawn.
4. Match `AddHs(MolFromSmiles(that SMILES))` onto the edited molecule and read the coordinates out in the query's
   order. The element sequence of the result is then checked against the SMILES order -- the same check
   `[given_poses]` makes -- so a mapping that went wrong is refused here, not six hours into a run.

Step 4 is the whole point: it is what lets a hand edit enter a pipeline as a pose instead of a SMILES string.

One file is refused outright: a **2-D depiction**. A drawing saved from a 2-D view round-trips as a conformer
with every z = 0, which `[given_poses]` would take on trust and put into an SCF, and a flat benzoic acid returns
a number like any other. Nothing downstream can tell that from a conformer, so it is caught here.

## What the provenance says

Every record this module writes carries `smeltery_geometry_source` and, for a hand edit,
`smeltery_edited_by_hand = 1`, the file it came from with that file's sha256, and the candidate it was edited
from when the exported pose still says so. A reader of the geometry file can therefore always tell a drawn
conformer from a computed one. That matters because `[given_poses]` takes coordinates **on trust**: nothing
downstream re-derives them, and `docs/tiers/given_poses.md` is explicit that a supplied pose is not licensed to
be called a bound pose.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

#: Suffixes `read_edits` understands. An `.xyz` is deliberately absent: it has no bonds, so no SMILES.
SUFFIXES = (".sdf", ".mol", ".cjson", ".json")

#: SDF properties a record written here carries, beyond the candidate name in the title.
PROVENANCE_PROPS = (
    "smeltery_geometry_source",
    "smeltery_edited_by_hand",
    "smeltery_source_file",
    "smeltery_source_sha256",
    "smeltery_source_record",
    "smeltery_derived_from",
    "smeltery_derived_from_pose",
    "smeltery_imported_at",
    "smeltery_notes",
)


class EditRefused(ValueError):
    """A file, or one record of it, cannot become a candidate; the message says why."""


@dataclass(frozen=True)
class Edited:
    """One molecule read back from Avogadro, already in `AddHs(MolFromSmiles(smiles))` atom order.

    `coords_ang` row k is atom k of that order, in Angstrom. `notes` says what had to be done to read it (a
    hydrogen added, a match made without stereochemistry); it goes into the record and into what the command
    prints, because each note is a way the geometry is not exactly the file's.
    """

    source: Path
    source_sha256: str
    record: int  # 1-based record within the file
    title: str | None  # the record's own name, if it has one
    smiles: str
    symbols: tuple[str, ...]
    coords_ang: np.ndarray
    notes: tuple[str, ...] = ()
    derived_from: str | None = None  # the exported candidate it was edited from, when the file still says
    derived_from_pose: int | None = None


def file_sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _mol_from_cjson(text: str, source: str):
    """An RDKit mol from Avogadro's Chemical JSON: elements, 3-D coordinates, bonds and formal charges.

    Avogadro writes Kekule bond orders (1/2/3), so aromaticity is perceived by `SanitizeMol`, as it is for an
    SDF. A file with no bond block is refused rather than guessed at: bond perception from coordinates alone is
    a different problem, and getting it silently wrong would change the molecule.
    """
    from rdkit import Chem
    from rdkit.Geometry import Point3D

    try:
        doc = json.loads(text)
    except json.JSONDecodeError as e:
        raise EditRefused(f"{source}: not valid JSON ({e.msg})") from None
    if not isinstance(doc, dict):
        raise EditRefused(f"{source}: not a Chemical JSON object")
    atoms = doc.get("atoms") or {}
    numbers = ((atoms.get("elements") or {}).get("number")) or []
    flat = ((atoms.get("coords") or {}).get("3d")) or []
    if not numbers:
        raise EditRefused(f"{source}: no atoms (atoms.elements.number is empty)")
    if len(flat) != 3 * len(numbers):
        raise EditRefused(
            f"{source}: {len(numbers)} atoms but {len(flat)} coordinate values (atoms.coords.3d must be 3 per atom)"
        )
    bonds = doc.get("bonds") or {}
    index = ((bonds.get("connections") or {}).get("index")) or []
    orders = bonds.get("order") or []
    if not index:
        raise EditRefused(
            f"{source}: no bonds (bonds.connections.index is empty); a file without bonds has no molecule to read. "
            "Save from Avogadro as cjson or SDF with the bonds it shows."
        )
    if len(index) % 2:
        raise EditRefused(f"{source}: bonds.connections.index has an odd length ({len(index)}); it is atom pairs")
    pairs = [(int(index[i]), int(index[i + 1])) for i in range(0, len(index), 2)]
    if len(orders) not in (0, len(pairs)):
        raise EditRefused(f"{source}: {len(pairs)} bonds but {len(orders)} bond orders")
    kinds = {1: Chem.BondType.SINGLE, 2: Chem.BondType.DOUBLE, 3: Chem.BondType.TRIPLE}
    rw = Chem.RWMol()
    charges = atoms.get("formalCharges") or []
    for k, z in enumerate(numbers):
        a = Chem.Atom(int(z))
        if k < len(charges):
            a.SetFormalCharge(int(charges[k]))
        a.SetNoImplicit(False)
        rw.AddAtom(a)
    n = rw.GetNumAtoms()
    for k, (i, j) in enumerate(pairs):
        if not (0 <= i < n and 0 <= j < n):
            raise EditRefused(f"{source}: bond {k + 1} names atom {max(i, j)}, but there are {n} atoms")
        order = int(orders[k]) if k < len(orders) else 1
        if order not in kinds:
            raise EditRefused(f"{source}: bond {k + 1} has order {order}; only 1, 2 and 3 are read")
        if rw.GetBondBetweenAtoms(i, j) is None:
            rw.AddBond(i, j, kinds[order])
    conf = Chem.Conformer(n)
    for k in range(n):
        conf.SetAtomPosition(k, Point3D(float(flat[3 * k]), float(flat[3 * k + 1]), float(flat[3 * k + 2])))
    conf.Set3D(True)
    mol = rw.GetMol()
    mol.AddConformer(conf, assignId=True)
    try:
        Chem.SanitizeMol(mol)
    except Exception as e:  # noqa: BLE001 -- RDKit raises several unrelated types here
        raise EditRefused(f"{source}: RDKit cannot make chemical sense of this molecule ({e})") from None
    name = (doc.get("name") or "").strip() or ((doc.get("properties") or {}).get("name") or "").strip()
    if name:
        mol.SetProp("_Name", name)
    return mol


def _mols_of(path: Path) -> list:
    """Every molecule in `path`, in file order, with hydrogens kept as written."""
    from rdkit import Chem

    text = path.read_text(encoding="utf-8", errors="replace")
    suffix = path.suffix.lower()
    if suffix in (".cjson", ".json"):
        return [_mol_from_cjson(text, path.name)]
    if suffix == ".mol":
        mol = Chem.MolFromMolBlock(text, removeHs=False, sanitize=True)
        if mol is None:
            raise EditRefused(f"{path.name}: RDKit cannot read this MOL block")
        return [mol]
    if suffix == ".sdf":
        supplier = Chem.SDMolSupplier()
        supplier.SetData(text, removeHs=False, sanitize=True)
        return list(supplier)  # a None entry is a record RDKit refused; `read_edits` reports it by number
    raise EditRefused(f"{path.name}: only {', '.join(SUFFIXES)} are read (an .xyz has no bonds, so no SMILES)")


def in_smiles_order(mol, *, source: str, record: int) -> tuple[str, tuple[str, ...], np.ndarray, tuple[str, ...]]:
    """(canonical SMILES, symbols, coordinates, notes) with the geometry in `AddHs(MolFromSmiles(smiles))` order.

    The molecule is taken as drawn: stereochemistry is read off the coordinates, not off whatever the file
    declared, so the SMILES describes what the chemist left on the screen. Raises `EditRefused` when there is no
    conformer, or when the SMILES cannot be matched back onto the molecule -- which would mean writing
    coordinates onto the wrong atoms.
    """
    from rdkit import Chem

    from .gates import mol_with_h

    where = f"{source} record {record}"
    if mol.GetNumConformers() == 0:
        raise EditRefused(f"{where}: no coordinates at all")
    if not mol.GetConformer().Is3D():
        # A 2-D depiction round-trips through SDF as a conformer with every z = 0, and RDKit marks it 2-D.
        # `[given_poses]` takes coordinates on trust, so a flat molecule would go into an SCF and come back with
        # a number: refusing here is the only place this is caught. Avogadro writes the 3-D flag for a 3-D view.
        raise EditRefused(
            f"{where}: these are 2-D coordinates, not a conformer. A flat molecule cannot be a pose. In Avogadro, "
            "build or optimize it in 3-D first (Extensions > Calculate > Optimize Geometry), then save it again."
        )
    notes: list[str] = []
    mol = Chem.Mol(mol)
    before = mol.GetNumAtoms()
    try:
        mol = Chem.AddHs(mol, addCoords=True)
    except Exception as e:  # noqa: BLE001
        raise EditRefused(f"{where}: hydrogens could not be added ({e})") from None
    added = mol.GetNumAtoms() - before
    if added:
        notes.append(f"{added} hydrogen(s) the file left implicit were added at RDKit's standard geometry")
    Chem.AssignStereochemistryFrom3D(mol)
    smiles = Chem.MolToSmiles(Chem.RemoveHs(Chem.Mol(mol)))
    if not smiles:
        raise EditRefused(f"{where}: no SMILES could be written for this molecule")
    want = mol_with_h(smiles)
    match = mol.GetSubstructMatch(want, useChirality=True)
    if not match:
        match = mol.GetSubstructMatch(want, useChirality=False)
        if match:
            notes.append("the SMILES matched only with stereochemistry ignored; check the drawn stereocentres")
    if len(match) != want.GetNumAtoms():
        raise EditRefused(
            f"{where}: the molecule ({mol.GetNumAtoms()} atoms) could not be matched onto its own SMILES "
            f"{smiles!r} ({want.GetNumAtoms()} atoms), so its coordinates cannot be put in smeltery's atom "
            "order; refusing rather than writing them onto the wrong atoms"
        )
    positions = np.asarray(mol.GetConformer().GetPositions(), dtype=float)
    coords = np.array([positions[i] for i in match], dtype=float)
    symbols = tuple(a.GetSymbol() for a in want.GetAtoms())
    got = tuple(mol.GetAtomWithIdx(i).GetSymbol() for i in match)
    if got != symbols:  # the check `[given_poses]` makes, made here instead of six hours into a run
        raise EditRefused(
            f"{where}: the mapped element sequence {''.join(got)} is not the SMILES-with-hydrogens order "
            f"{''.join(symbols)}; refusing to write coordinates onto the wrong atoms"
        )
    return smiles, symbols, coords, tuple(notes)


def read_edits(path: str | Path) -> list[Edited]:
    """Every molecule of one file Avogadro saved, in `AddHs(MolFromSmiles(smiles))` atom order.

    A record RDKit refuses, or one this module cannot map, raises `EditRefused` naming the record: a silent skip
    would let a chemist believe their edit was imported when it was not.
    """
    path = Path(path)
    if not path.is_file():
        raise EditRefused(f"{path}: no such file")
    digest = file_sha256(path)
    out: list[Edited] = []
    for i, mol in enumerate(_mols_of(path), start=1):
        if mol is None:
            raise EditRefused(f"{path.name} record {i}: RDKit cannot read this record")
        smiles, symbols, coords, notes = in_smiles_order(mol, source=path.name, record=i)
        title = (mol.GetProp("_Name").strip() or None) if mol.HasProp("_Name") else None
        came = mol.GetProp("smeltery_candidate").strip() if mol.HasProp("smeltery_candidate") else ""
        pose = None
        if mol.HasProp("smeltery_pose_index"):
            try:
                pose = int(str(mol.GetProp("smeltery_pose_index")).strip())
            except ValueError:
                pose = None
        out.append(
            Edited(
                source=path,
                source_sha256=digest,
                record=i,
                title=title,
                smiles=smiles,
                symbols=symbols,
                coords_ang=coords,
                notes=notes,
                derived_from=came or None,
                derived_from_pose=pose,
            )
        )
    if not out:
        raise EditRefused(f"{path.name}: no molecule in this file")
    return out


def record_for(name: str, smiles: str, coords_ang, *, provenance: dict):
    """One RDKit mol for the geometry file: `AddHs(MolFromSmiles(smiles))` with `coords_ang` as its conformer,
    titled `name`, carrying `provenance` as SDF properties.

    `coords_ang` must already be in that atom order (`in_smiles_order` puts it there); row k is atom k.
    """
    from .decisions import sdf_line, sdf_value
    from .gates import add_pose_conformer, mol_with_h

    mol = mol_with_h(smiles)
    coords = np.asarray(coords_ang, dtype=float)
    if coords.shape != (mol.GetNumAtoms(), 3):
        raise EditRefused(
            f"{name}: {coords.shape[0]} coordinate rows for {mol.GetNumAtoms()} atoms of {smiles!r}; "
            "the geometry is not in this molecule's atom order"
        )
    add_pose_conformer(mol, coords, set_3d=True)
    mol.SetProp("_Name", sdf_line(name))
    mol.SetProp("smiles", sdf_value(smiles))
    for key in PROVENANCE_PROPS:
        value = provenance.get(key)
        if value is not None and value != "":
            mol.SetProp(key, sdf_value(value))
    return mol


def provenance_of(edit: Edited, *, name: str) -> dict:
    """The provenance properties of a hand edit's record. `name` is the candidate it becomes."""
    return {
        "smeltery_geometry_source": "avogadro-edit",
        "smeltery_edited_by_hand": "1",
        "smeltery_source_file": edit.source.name,
        "smeltery_source_sha256": edit.source_sha256,
        "smeltery_source_record": str(edit.record),
        "smeltery_derived_from": edit.derived_from or "",
        "smeltery_derived_from_pose": "" if edit.derived_from_pose is None else str(edit.derived_from_pose),
        "smeltery_imported_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "smeltery_notes": "; ".join(edit.notes),
    }


def write_geometry_sdf(path: str | Path, records: list) -> Path:
    """Write `records` (from `record_for`) as one SDF, one record per candidate. Returns `path`."""
    from rdkit import Chem

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with Chem.SDWriter(str(path)) as w:
        for mol in records:
            w.write(mol)
    return path
