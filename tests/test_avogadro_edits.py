"""The way back from Avogadro: a molecule edited there becomes a candidate with the geometry that was drawn.

The claim worth pinning is the atom order. Avogadro writes atoms in its own order, smeltery keeps every pose in
`AddHs(MolFromSmiles(smiles))` order, and `[given_poses]` refuses a permuted record. So these tests feed
deliberately permuted files in, and check both that the coordinates come back on the right atoms and that the
file the import writes is one `methods.given_poses.poses_from_sdf` actually accepts.
"""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import numpy as np
import pytest
from rdkit import Chem
from rdkit.Chem import AllChem

from smeltery.avogadro import import_edits
from smeltery.avogadro_edits import (
    EditRefused,
    provenance_of,
    read_edits,
    record_for,
    write_geometry_sdf,
)
from smeltery.gates import mol_with_h
from smeltery.methods.given_poses import poses_from_sdf

PARENT = "OC(=O)c1ccccc1"
EDITED = "OC(=O)c1ccc(F)cc1"  # the parent with a para F: what a chemist draws in two clicks

PIPELINE = """\
# a comment that must survive the edit
campaign = "mwe-benzoic-cli"
parent = "benzoic"

[candidates]
benzoic = "OC(=O)c1ccccc1"
4-Cl = "OC(=O)c1ccc(Cl)cc1"

[[pocket.site]]
q = 1.0
atom = 0
from_atom = 1
distance = 3.0

[cut]
keep = 1
z = 2.0
floor = 0.0
"""


def _embedded(smiles: str, seed: int = 11) -> Chem.Mol:
    mol = mol_with_h(smiles)
    assert AllChem.EmbedMolecule(mol, randomSeed=seed) == 0
    return mol


def _permuted(mol: Chem.Mol, seed: int = 3) -> tuple[Chem.Mol, list[int]]:
    """`mol` with its atoms in a different order, as an editor that rebuilt the molecule would write it.

    Returns the renumbered mol and the order, where `order[new] = old`.
    """
    order = list(range(mol.GetNumAtoms()))
    np.random.default_rng(seed).shuffle(order)
    assert order != list(range(mol.GetNumAtoms()))
    return Chem.RenumberAtoms(mol, [int(i) for i in order]), [int(i) for i in order]


def _sdf_text(mols: list[Chem.Mol]) -> str:
    import io

    buf = io.StringIO()
    with Chem.SDWriter(buf) as w:
        for m in mols:
            w.write(m)
    return buf.getvalue()


def _cjson(mol: Chem.Mol, name: str | None = None) -> str:
    """`mol` as the Chemical JSON Avogadro saves: elements, flat 3-D coordinates, bond pairs and orders."""
    conf = mol.GetConformer()
    orders = {Chem.BondType.SINGLE: 1, Chem.BondType.DOUBLE: 2, Chem.BondType.TRIPLE: 3}
    kekule = Chem.Mol(mol)
    Chem.Kekulize(kekule, clearAromaticFlags=True)
    doc = {
        "chemicalJson": 1,
        "atoms": {
            "elements": {"number": [a.GetAtomicNum() for a in mol.GetAtoms()]},
            "coords": {"3d": [float(v) for xyz in conf.GetPositions() for v in xyz]},
        },
        "bonds": {
            "connections": {"index": [i for b in kekule.GetBonds() for i in (b.GetBeginAtomIdx(), b.GetEndAtomIdx())]},
            "order": [orders[b.GetBondType()] for b in kekule.GetBonds()],
        },
    }
    if name:
        doc["name"] = name
    return json.dumps(doc)


# --------------------------------------------------------------------------------------------------
# Reading a drawn molecule back


def test_a_permuted_sdf_comes_back_on_the_right_atoms(tmp_path):
    """The whole point: the editor's atom order is mapped onto smeltery's, coordinates and all."""
    canonical = _embedded(EDITED)
    shuffled, order = _permuted(canonical)
    path = tmp_path / "edited.sdf"
    path.write_text(_sdf_text([shuffled]))

    (edit,) = read_edits(path)

    assert edit.smiles == Chem.MolToSmiles(Chem.MolFromSmiles(EDITED))
    want = mol_with_h(edit.smiles)
    assert edit.symbols == tuple(a.GetSymbol() for a in want.GetAtoms())
    # Every atom of the shuffled file must appear, once, at its canonical index.
    shuffled_xyz = np.asarray(shuffled.GetConformer().GetPositions())
    inverse = {old: new for new, old in enumerate(order)}
    expected = np.array([shuffled_xyz[inverse[i]] for i in range(canonical.GetNumAtoms())])
    # An SDF holds 4 decimal places, so the round trip is exact only to 1e-4 A.
    assert np.allclose(np.sort(edit.coords_ang, axis=0), np.sort(expected, axis=0), atol=1e-4)


def test_the_mapped_coordinates_are_the_drawn_ones(tmp_path):
    """Not merely the same set of points: each coordinate sits on an atom of the element it was drawn on.

    This is what a wrong mapping would break while still passing the element-sequence check: the symbols would
    be right and the coordinates would be on the wrong atoms of the same element.
    """
    shuffled, _ = _permuted(_embedded(EDITED))
    path = tmp_path / "edited.sdf"
    path.write_text(_sdf_text([shuffled]))
    (edit,) = read_edits(path)
    drawn = np.asarray(shuffled.GetConformer().GetPositions())
    for symbol, xyz in zip(edit.symbols, edit.coords_ang, strict=True):
        near = [a for a in shuffled.GetAtoms() if np.allclose(drawn[a.GetIdx()], xyz, atol=1e-4)]
        assert len(near) == 1, f"{symbol} at {xyz} matches {len(near)} drawn atoms"
        assert near[0].GetSymbol() == symbol


def test_avogadros_own_cjson_is_read(tmp_path):
    mol = _embedded(EDITED)
    path = tmp_path / "edited.cjson"
    path.write_text(_cjson(mol, name="my-edit"))
    (edit,) = read_edits(path)
    assert edit.smiles == Chem.MolToSmiles(Chem.MolFromSmiles(EDITED))
    assert edit.title == "my-edit"
    assert np.allclose(np.sort(edit.coords_ang, axis=0), np.sort(mol.GetConformer().GetPositions(), axis=0))


def test_a_cjson_without_bonds_is_refused(tmp_path):
    doc = json.loads(_cjson(_embedded(EDITED)))
    doc["bonds"] = {}
    path = tmp_path / "points.cjson"
    path.write_text(json.dumps(doc))
    with pytest.raises(EditRefused, match="no bonds"):
        read_edits(path)


def test_an_xyz_is_refused_for_having_no_molecule(tmp_path):
    path = tmp_path / "edited.xyz"
    path.write_text("1\n\nC 0.0 0.0 0.0\n")
    with pytest.raises(EditRefused, match="no bonds"):
        read_edits(path)


def test_implicit_hydrogens_are_added_and_said_so(tmp_path):
    """An editor that wrote only heavy atoms still gives a candidate, with the addition on the record."""
    heavy = Chem.RemoveHs(_embedded(EDITED))  # 3-D, hydrogens implicit: what some editors write
    path = tmp_path / "heavy.sdf"
    path.write_text(_sdf_text([heavy]))
    (edit,) = read_edits(path)
    assert edit.smiles == Chem.MolToSmiles(Chem.MolFromSmiles(EDITED))
    assert len(edit.symbols) == mol_with_h(EDITED).GetNumAtoms()
    assert any("hydrogen" in n for n in edit.notes)


def test_a_flat_depiction_is_refused(tmp_path):
    """A 2-D drawing saved as SDF would otherwise go into an SCF as a flat molecule and come back with a number."""
    flat = Chem.AddHs(Chem.MolFromSmiles(EDITED))
    AllChem.Compute2DCoords(flat)
    path = tmp_path / "flat.sdf"
    path.write_text(_sdf_text([flat]))
    with pytest.raises(EditRefused, match="2-D coordinates"):
        read_edits(path)


def test_a_molecule_with_no_conformer_at_all_is_refused():
    from smeltery.avogadro_edits import in_smiles_order

    with pytest.raises(EditRefused, match="no coordinates"):
        in_smiles_order(Chem.AddHs(Chem.MolFromSmiles(EDITED)), source="x.sdf", record=1)


def test_the_exported_poses_provenance_is_carried_back(tmp_path):
    """A pose SDF smeltery wrote carries `smeltery_candidate`; an edit of it says which candidate it came from."""
    mol = _embedded(EDITED)
    mol.SetProp("smeltery_candidate", "4-F")
    mol.SetProp("smeltery_pose_index", "2")
    path = tmp_path / "edited.sdf"
    path.write_text(_sdf_text([mol]))
    (edit,) = read_edits(path)
    assert edit.derived_from == "4-F"
    assert edit.derived_from_pose == 2


def test_every_record_of_a_multi_record_file_is_read(tmp_path):
    path = tmp_path / "two.sdf"
    path.write_text(_sdf_text([_embedded(PARENT), _embedded(EDITED)]))
    edits = read_edits(path)
    assert [e.record for e in edits] == [1, 2]
    assert {e.smiles for e in edits} == {Chem.MolToSmiles(Chem.MolFromSmiles(s)) for s in (PARENT, EDITED)}


def test_an_unreadable_record_is_named_not_skipped(tmp_path):
    """A silent skip would let someone believe their edit was imported when it was not."""
    good = _sdf_text([_embedded(PARENT)])
    head = "".join(good.splitlines(True)[:4])
    broken = head + "  0.0000    0.0000    0.0000 Qq  0  0\nM  END\n$$$$\n"
    path = tmp_path / "two.sdf"
    path.write_text(good + broken)
    with pytest.raises(EditRefused, match="record 2"):
        read_edits(path)


# --------------------------------------------------------------------------------------------------
# Writing the geometry file


def test_record_for_refuses_a_geometry_of_the_wrong_length():
    with pytest.raises(EditRefused, match="atom order"):
        record_for("x", EDITED, np.zeros((3, 3)), provenance={})


def test_the_written_record_carries_its_provenance(tmp_path):
    shuffled, _ = _permuted(_embedded(EDITED))
    src = tmp_path / "edited.sdf"
    src.write_text(_sdf_text([shuffled]))
    (edit,) = read_edits(src)
    out = write_geometry_sdf(
        tmp_path / "geom.sdf",
        [record_for("4-F", edit.smiles, edit.coords_ang, provenance=provenance_of(edit, name="4-F"))],
    )
    (back,) = list(Chem.SDMolSupplier(str(out), removeHs=False))
    assert back.GetProp("_Name") == "4-F"
    assert back.GetProp("smeltery_geometry_source") == "avogadro-edit"
    assert back.GetProp("smeltery_edited_by_hand") == "1"
    assert back.GetProp("smeltery_source_file") == "edited.sdf"
    assert back.GetProp("smeltery_source_sha256") == edit.source_sha256


# --------------------------------------------------------------------------------------------------
# Into a pipeline


def _pipeline(tmp_path) -> Path:
    path = tmp_path / "pipe" / "pipeline.toml"
    path.parent.mkdir(parents=True)
    path.write_text(PIPELINE)
    return path


def _edit_file(tmp_path, smiles: str = EDITED, name: str = "4-F") -> Path:
    mol, _ = _permuted(_embedded(smiles))
    mol.SetProp("_Name", name)
    path = tmp_path / f"{name}.sdf"
    path.write_text(_sdf_text([mol]))
    return path


def test_import_adds_the_candidate_and_keeps_the_comments(tmp_path):
    pipeline = _pipeline(tmp_path)
    path, geometry, new, did = import_edits([_edit_file(tmp_path)], pipeline)
    text = path.read_text()
    assert "# a comment that must survive the edit" in text
    cfg = tomllib.loads(text)
    assert cfg["candidates"]["4-F"] == Chem.MolToSmiles(Chem.MolFromSmiles(EDITED))
    assert cfg["candidates"]["benzoic"] == PARENT  # untouched
    assert "given_poses" not in cfg  # not switched without being asked
    assert geometry.exists()
    assert list(new) == ["4-F"]


def test_import_names_from_the_flag_over_the_title(tmp_path):
    pipeline = _pipeline(tmp_path)
    import_edits([_edit_file(tmp_path)], pipeline, names=["para-fluoro"])
    assert "para-fluoro" in tomllib.loads(pipeline.read_text())["candidates"]


def test_a_molecule_already_a_candidate_is_refused_and_nothing_is_written(tmp_path):
    pipeline = _pipeline(tmp_path)
    before = pipeline.read_text()
    with pytest.raises(EditRefused, match="already a candidate"):
        import_edits([_edit_file(tmp_path, PARENT, "whatever")], pipeline)
    assert pipeline.read_text() == before
    assert not (pipeline.parent / "avogadro-edits.sdf").exists()


def test_a_name_already_a_candidate_is_refused(tmp_path):
    pipeline = _pipeline(tmp_path)
    with pytest.raises(EditRefused, match="already exists"):
        import_edits([_edit_file(tmp_path)], pipeline, names=["4-Cl"])


def test_given_poses_writes_a_record_the_tier_accepts(tmp_path):
    """The cross-check that matters: `[given_poses]` reads the file the import wrote, for every candidate."""
    pipeline = _pipeline(tmp_path)
    path, geometry, new, did = import_edits([_edit_file(tmp_path)], pipeline, given_poses=True, seed=5)
    cfg = tomllib.loads(path.read_text())
    assert cfg["given_poses"] == {"file": "avogadro-edits.sdf", "seed": 5}

    poses = poses_from_sdf(geometry, cfg["candidates"])
    assert set(poses) == {"benzoic", "4-Cl", "4-F"}
    for name, smiles in cfg["candidates"].items():
        assert tuple(poses[name].symbols) == tuple(a.GetSymbol() for a in mol_with_h(smiles).GetAtoms())

    # the hand edit's own coordinates, not a re-embedding
    (edit,) = read_edits(_edit_file(tmp_path))
    assert np.allclose(poses["4-F"].coords_ang, edit.coords_ang)


def test_given_poses_marks_which_geometry_is_drawn_and_which_is_embedded(tmp_path):
    pipeline = _pipeline(tmp_path)
    _, geometry, _, _ = import_edits([_edit_file(tmp_path)], pipeline, given_poses=True)
    sources = {
        m.GetProp("_Name"): m.GetProp("smeltery_geometry_source")
        for m in Chem.SDMolSupplier(str(geometry), removeHs=False)
    }
    assert sources["4-F"] == "avogadro-edit"
    assert sources["benzoic"].startswith("etkdg:")
    assert sources["4-Cl"].startswith("etkdg:")


def test_given_poses_is_refused_beside_a_parent_pose_source(tmp_path):
    pipeline = _pipeline(tmp_path)
    pipeline.write_text(PIPELINE + '\n[bound_pose]\nfile = "b.sdf"\nseed = 1\n')
    before = pipeline.read_text()
    with pytest.raises(EditRefused, match="bound_pose"):
        import_edits([_edit_file(tmp_path)], pipeline, given_poses=True)
    assert pipeline.read_text() == before


def test_a_pipeline_that_stops_checking_is_put_back(tmp_path):
    """`import_edits` validates with `load_config`; a config that fails is restored, not left half-edited."""
    pipeline = _pipeline(tmp_path)
    pipeline.write_text(PIPELINE.replace("keep = 1", "keep = 99"))  # more survivors than analogues
    before = pipeline.read_text()
    with pytest.raises(EditRefused):
        import_edits([_edit_file(tmp_path)], pipeline)
    assert pipeline.read_text() == before


def test_import_takes_a_pipeline_folder(tmp_path):
    pipeline = _pipeline(tmp_path)
    path, _, _, _ = import_edits([_edit_file(tmp_path)], pipeline.parent)
    assert path == pipeline


def test_more_names_than_molecules_is_refused(tmp_path):
    pipeline = _pipeline(tmp_path)
    with pytest.raises(EditRefused, match="--name"):
        import_edits([_edit_file(tmp_path)], pipeline, names=["a", "b"])
