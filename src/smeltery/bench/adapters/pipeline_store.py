"""Workspace pipelines on disk: ROOT/pipelines/<name>/config.toml plus the input files it reads."""

from __future__ import annotations

import builtins
import hashlib
import json
import secrets
import shutil
import threading
from pathlib import Path

from smeltery.record import file_sha256

from ..ports.pipeline_store import (
    CONFIG,
    FILENAME,
    LINEAGE,
    NAME,
    InputFile,
    PipelineFile,
    StaleWrite,
    check_file_name,
    check_pipeline_name,
)
from ._files import atomic_write, tmp_pattern

__all__ = ["CONFIG", "FILENAME", "FilesystemPipelineStore"]

#: Temp-file prefixes for the two in-flight writes; `clone` ignores exactly these.
_CONFIG_TMP = ".config-"
_UPLOAD_TMP = ".upload-"
_LINEAGE_TMP = ".lineage-"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


_SHA_CACHE: dict[tuple[str, int, int], str] = {}


def _sha_file(path: Path) -> str:
    """sha256 of the file, remembered in-process by (path, size, mtime_ns) so a listing hashes a file once."""
    st = path.stat()
    key = (str(path), st.st_size, st.st_mtime_ns)
    if key not in _SHA_CACHE:
        _SHA_CACHE[key] = file_sha256(path)
    return _SHA_CACHE[key]


def _read_lineage(folder: Path) -> dict:
    """The folder's `.lineage.json`, or {} when it has none or cannot be read as an object. A damaged sidecar is
    treated as absent rather than raised on: it holds provenance, and a pipeline whose provenance is unreadable is
    still a pipeline the user can open and run."""
    try:
        got = json.loads((folder / LINEAGE).read_bytes().decode("utf-8"))
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def _write_lineage(folder: Path, body: dict) -> None:
    atomic_write(folder / LINEAGE, json.dumps(body, indent=2) + "\n", prefix=_LINEAGE_TMP)


class FilesystemPipelineStore:
    def __init__(self, root: str | Path):
        self.dir = Path(root) / "pipelines"
        self._lock = threading.Lock()

    def _folder(self, name: str) -> Path:
        check_pipeline_name(name)
        return self.dir / name

    def list(self) -> builtins.list[str]:
        if not self.dir.is_dir():
            return []
        return sorted(p.name for p in self.dir.iterdir() if NAME.fullmatch(p.name) and (p / CONFIG).is_file())

    def get(self, name: str) -> PipelineFile:
        folder = self._folder(name)
        try:
            text = (folder / CONFIG).read_bytes().decode("utf-8")
        except FileNotFoundError as e:
            raise KeyError(name) from e
        return PipelineFile(name, text, _sha(text), folder, *self._identity(folder))

    def _identity(self, folder: Path) -> tuple[str, dict | None]:
        """(pipeline_id, parent_run) for `folder`, minting and writing an id for a pipeline that has none.

        A pipeline made before pipelines had ids adopts one the first time it is read, so `pipeline_id` is never
        None and a run launched from it can always say where it came from. Minting is done under the store's lock
        and re-reads first, so two concurrent reads of the same new pipeline cannot hand out two different ids.
        """
        body = _read_lineage(folder)
        got = body.get("pipeline_id")
        if isinstance(got, str) and got:
            parent = body.get("parent_run")
            return got, parent if isinstance(parent, dict) else None
        with self._lock:
            body = _read_lineage(folder)  # another reader may have minted one while we waited
            got = body.get("pipeline_id")
            if not (isinstance(got, str) and got):
                got = secrets.token_hex(8)
                body = {**body, "pipeline_id": got}
                _write_lineage(folder, body)
        parent = body.get("parent_run")
        return got, parent if isinstance(parent, dict) else None

    @staticmethod
    def _write(folder: Path, text: str) -> None:
        atomic_write(folder / CONFIG, text, prefix=_CONFIG_TMP)

    def put(self, name: str, text: str, base_sha256: str | None) -> PipelineFile:
        with self._lock:
            current = self.get(name)
            if base_sha256 is None:
                raise StaleWrite(
                    name,
                    current.sha256,
                    f"pipeline {name!r} already exists: a base_sha256 is required to overwrite it",
                )
            if base_sha256 != current.sha256:
                raise StaleWrite(name, current.sha256)
            self._write(current.folder, text)
        return PipelineFile(name, text, _sha(text), current.folder, current.pipeline_id, current.parent_run)

    def create(self, name: str, text: str, files: dict[str, Path], parent_run: dict | None = None) -> PipelineFile:
        folder = self._folder(name)
        pipeline_id = secrets.token_hex(8)
        dests: list[tuple[Path, Path]] = []
        for rel, src in files.items():
            r = Path(rel)
            if r.is_absolute() or ".." in r.parts or r.name == "" or str(r) == CONFIG:
                raise ValueError(f"input path {rel!r} must be relative, inside the pipeline folder")
            dests.append((Path(src), folder / r))
        with self._lock:
            if folder.exists():
                raise FileExistsError(name)
            folder.mkdir(parents=True)
            try:
                for src, dest in dests:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(src, dest)
                self._write(folder, text)
                body: dict = {"pipeline_id": pipeline_id}
                if parent_run is not None:
                    body["parent_run"] = parent_run
                _write_lineage(folder, body)
            except BaseException:
                shutil.rmtree(folder, ignore_errors=True)
                raise
        return PipelineFile(name, text, _sha(text), folder, pipeline_id, parent_run)

    def add_file(self, name: str, filename: str, data: bytes) -> str:
        check_file_name(filename)
        folder = self.get(name).folder
        with self._lock:
            dest = folder / filename
            if dest.exists() and dest.read_bytes() != data:
                stem, suffix = Path(filename).stem, Path(filename).suffix
                dest = folder / f"{stem}-{hashlib.sha256(data).hexdigest()[:8]}{suffix}"
            if not dest.exists():
                atomic_write(dest, data, prefix=_UPLOAD_TMP)
        return dest.name

    def files(self, name: str) -> builtins.list[InputFile]:
        folder = self.get(name).folder
        out = []
        for p in folder.iterdir():
            if p.is_file() and p.name != CONFIG and FILENAME.fullmatch(p.name):
                st = p.stat()
                out.append(InputFile(p.name, st.st_size, st.st_mtime, _sha_file(p)))
        return sorted(out, key=lambda f: (-f.mtime, f.name))

    def rename(self, old: str, new: str) -> PipelineFile:
        src, dst = self._folder(old), self._folder(new)
        with self._lock:
            if not (src / CONFIG).is_file():
                raise KeyError(old)
            if dst.exists():
                raise FileExistsError(new)
            src.rename(dst)
        return self.get(new)

    def clone(self, src: str, new: str) -> PipelineFile:
        source, dst = self.get(src).folder, self._folder(new)
        with self._lock:
            if dst.exists():
                raise FileExistsError(new)
            try:
                # `preview/` is derived from the config (and owned by a preview task), so a copy starts without it
                shutil.copytree(
                    source,
                    dst,
                    symlinks=True,
                    ignore=shutil.ignore_patterns(
                        "preview",
                        LINEAGE,
                        tmp_pattern(_CONFIG_TMP),
                        tmp_pattern(_UPLOAD_TMP),
                        tmp_pattern(_LINEAGE_TMP),
                    ),
                )
                # Two pipelines are two things however alike they start, so the copy gets an id of its own. The
                # source's parent run is carried over: the config did come from that run, and a copy of it still did.
                body: dict = {"pipeline_id": secrets.token_hex(8)}
                if (parent := _read_lineage(source).get("parent_run")) is not None:
                    body["parent_run"] = parent
                _write_lineage(dst, body)
            except BaseException:
                shutil.rmtree(dst, ignore_errors=True)
                raise
        return self.get(new)
