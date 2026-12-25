"""SDF and MOL2 paths are opened by Python, not by RDKit.

RDKit opens a path in C++ with the platform's narrow-character codec, so on Windows a path holding a non-ASCII
character cannot be opened. These tests use such a path on purpose: they pass on Linux either way, and they pin
the call shape that makes them pass on Windows too.
"""

from __future__ import annotations

import pathlib

import pytest

from smeltery import sdf_io

Chem = pytest.importorskip("rdkit.Chem")
AllChem = pytest.importorskip("rdkit.Chem.AllChem")

ACCENTED = "poses-Ångström"  # the shape of the directory that failed on a Windows runner


def _mol(smiles: str = "CCO"):
    mol = Chem.AddHs(Chem.MolFromSmiles(smiles))
    AllChem.EmbedMolecule(mol, randomSeed=0xF00D)
    return mol


def test_a_record_written_under_an_accented_path_reads_back(tmp_path):
    path = tmp_path / ACCENTED / "out.sdf"
    path.parent.mkdir()
    mol = _mol()
    mol.SetProp("_Name", "ethanol")
    with sdf_io.sdf_writer(path) as w:
        w.write(mol)
    assert path.is_file()
    back = sdf_io.read_sdf(path)
    assert len(back) == 1
    assert back[0].GetProp("_Name") == "ethanol"
    assert back[0].GetNumAtoms() == mol.GetNumAtoms()


def test_the_file_is_utf8_whatever_the_platform_codec_is(tmp_path):
    path = tmp_path / "out.sdf"
    mol = _mol()
    mol.SetProp("note", "Ångström")  # a property RDKit writes into the record
    with sdf_io.sdf_writer(path) as w:
        w.write(mol)
    assert "Ångström" in path.read_text(encoding="utf-8")


def test_a_failed_write_leaves_no_half_file(tmp_path):
    path = tmp_path / "out.sdf"
    with pytest.raises(RuntimeError):
        with sdf_io.sdf_writer(path) as w:
            w.write(_mol())
            raise RuntimeError("the caller gave up")
    assert not path.exists()


def test_an_empty_file_is_no_records(tmp_path):
    path = tmp_path / "empty.sdf"
    path.write_text("", encoding="utf-8")
    assert sdf_io.read_sdf(path) == []


def test_importing_the_module_does_not_require_rdkit():
    """Several callers import this at module level and guard rdkit themselves, so the import must stay cheap."""
    import importlib
    import sys

    assert "rdkit" not in repr(importlib.import_module("smeltery.sdf_io").__dict__.get("Chem", None))
    assert sys.modules["smeltery.sdf_io"] is sdf_io


def test_an_xyz_under_an_accented_path_reads_back(tmp_path):
    """`MolFromXYZFile` opens the path in C++, so a bound pose could not be read from a folder with an accent."""
    from rdkit import Chem
    from rdkit.Chem import rdDetermineBonds

    folder = tmp_path / "poses-Ångström"
    folder.mkdir()
    path = folder / "parent.xyz"
    path.write_text("3\nwater\nO 0.000 0.000 0.000\nH 0.960 0.000 0.000\nH -0.240 0.930 0.000\n", encoding="utf-8")

    mol = sdf_io.read_xyz(path)
    assert mol is not None and mol.GetNumAtoms() == 3
    rdDetermineBonds.DetermineConnectivity(mol)  # what bound_pose does next: it must survive the handoff
    assert mol.GetNumBonds() == 2
    assert [a.GetSymbol() for a in mol.GetAtoms()] == ["O", "H", "H"]
    assert Chem.MolToXYZBlock(mol)


def test_an_empty_xyz_is_no_molecule(tmp_path):
    path = tmp_path / "empty.xyz"
    path.write_text("", encoding="utf-8")
    assert sdf_io.read_xyz(path) is None


def test_the_external_sbdd_runner_writes_its_sdf_through_python():
    """That runner executes under DiffSBDD's own Python and imports nothing from smeltery, so it cannot use the
    helpers above and carries the same approach inline. Read as source, because calling it needs torch."""
    runner = (pathlib.Path(__file__).resolve().parent.parent / "src/smeltery/generate/_sbdd_runner.py").read_text(
        encoding="utf-8"
    )
    assert "Chem.SDWriter(str(" not in runner, "the writer is handed a path again, which Windows cannot open"
    assert 'write_text(buf.getvalue(), encoding="utf-8")' in runner
    assert "import smeltery" not in runner, "it must keep importing nothing from smeltery"
