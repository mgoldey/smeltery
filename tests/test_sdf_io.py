"""SDF and MOL2 paths are opened by Python, not by RDKit.

RDKit opens a path in C++ with the platform's narrow-character codec, so on Windows a path holding a non-ASCII
character cannot be opened. These tests use such a path on purpose: they pass on Linux either way, and they pin
the call shape that makes them pass on Windows too.
"""

from __future__ import annotations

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
