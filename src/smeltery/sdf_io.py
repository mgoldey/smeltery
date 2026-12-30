"""SDF and MOL2 files read and written by Python, never by RDKit's own file handling.

RDKit takes a *path* and opens it in C++ with the platform's narrow-character codec. On Windows that codec is the
active code page, not UTF-8, so a path holding an accented character cannot be opened at all: a run computes
everything and then fails to save its poses because the folder it was asked to write into has an accent in its
name. The content is not the problem; the path is.

So every path here is opened by Python with an explicit encoding, and RDKit is handed the text (`SetData`) or a
stream (`SDWriter`). Both are RDKit's own documented entry points and are already how this package handles SDF
text that never touches a file (`sdf_export.enriched_sdf`, `bench.ligand_io.parse_sdf`).
"""

from __future__ import annotations

import contextlib
import io
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # rdkit is imported inside each function: importing this module must not require it
    from rdkit import Chem


@contextlib.contextmanager
def sdf_writer(path: Path, *, kekulize: bool = True) -> Iterator[Chem.SDWriter]:
    """An `SDWriter` whose records land in `path` as UTF-8, written by Python when the block ends.

    Nothing is written if the block raises, so a failed write leaves no half-file for the next run to read.
    """
    from rdkit import Chem

    buf = io.StringIO()
    writer = Chem.SDWriter(buf)
    if not kekulize:
        writer.SetKekulize(False)
    try:
        yield writer
    finally:
        writer.close()  # flushes the last record into buf
    path.write_text(buf.getvalue(), encoding="utf-8")


def read_sdf(path: Path, *, sanitize: bool = True, remove_hs: bool = False) -> list[Chem.Mol | None]:
    """Every record of `path`, with None for one RDKit cannot parse.

    An empty file is no records: `SDMolSupplier` refuses to open one (OSError), and a generator that produced
    nothing leaves one behind.
    """
    from rdkit import Chem

    text = path.read_text(encoding="utf-8")
    if not text.strip():
        return []
    supplier = Chem.SDMolSupplier()
    supplier.SetData(text, sanitize=sanitize, removeHs=remove_hs)
    return list(supplier)


def read_xyz(path: Path) -> Chem.Mol | None:
    """The molecule in XYZ file `path`, with no bonds perceived (that is the caller's step), or None.

    `MolFromXYZFile` opens the path in C++; this reads it as UTF-8 in Python and hands RDKit the block.
    """
    from rdkit import Chem

    text = path.read_text(encoding="utf-8")
    if not text.strip():
        return None
    return Chem.MolFromXYZBlock(text)


def read_mol2(path: Path, *, sanitize: bool = True, remove_hs: bool = False) -> Chem.Mol | None:
    """`path` as one molecule, or None if RDKit cannot parse it."""
    from rdkit import Chem

    text = path.read_text(encoding="utf-8")
    return Chem.MolFromMol2Block(text, sanitize=sanitize, removeHs=remove_hs)
