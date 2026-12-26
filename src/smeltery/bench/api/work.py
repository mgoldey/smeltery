"""Tasks, pipelines and structures: the parts of Bench that start or prepare work.

A pipeline is always carried as its TOML. Every edit goes through `smeltery.gui.pipeline.Pipeline` and comes back as
TOML plus every issue `Pipeline.check()` finds, so the editor never holds a second copy of the rules or the state.
"""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from rdkit import Chem
from rdkit.Chem import AllChem

from smeltery.bench.progress import out_dir_of
from smeltery.bench.provisional import provisional_pose
from smeltery.checkpoint import PARTIAL
from smeltery.gates import add_pose_conformer, mol_with_h
from smeltery.methods.catalog import catalog, catalog_json, method
from smeltery.structure_check import check_pdb
from smeltery.tasks import read_tail

from . import models as M
from .common import ports, task_model

_log = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["work"])


# ---------------------------------------------------------------------------------------------------- tasks


def _task(request: Request, t: Any) -> M.Task:
    d = dict(t.to_dict() if hasattr(t, "to_dict") else t)
    # only a live run has progress; a finished one has deleted its checkpoint, and a stale file must not show
    if d.get("status") == "running":
        progress = ports(request).run_progress  # one per app: see `create_app`
        return task_model(d, progress=progress.of_task(list(d.get("command") or []), d.get("cwd") or ""))
    return task_model(d)


@router.get("/tasks", response_model=list[M.Task], responses={503: {"model": M.Problem}})
def list_tasks(request: Request, limit: int = Query(100, ge=1, le=1000)) -> Any:
    """The newest `limit` tasks; queued and running ones are always chosen before finished ones."""
    try:
        return [_task(request, t) for t in ports(request).task_queue.list(limit=limit)]
    except Exception as e:  # noqa: BLE001 - a dead backend degrades this panel, not the app
        _log.warning("the task queue could not list tasks", exc_info=True)
        return JSONResponse(status_code=503, content={"reason": str(e)})


@router.get("/tasks/{task_id}/log", response_model=M.TaskLog)
def task_log(request: Request, task_id: str, lines: int = 200) -> M.TaskLog:
    try:
        return M.TaskLog(log=ports(request).task_queue.tail_log(task_id, lines=lines))
    except KeyError as e:
        raise HTTPException(status_code=404, detail=f"no task {task_id}") from e


@router.get("/tasks/{task_id}/calcs", response_model=M.TaskCalcs)
def task_calcs(request: Request, task_id: str, lines: int = Query(200, ge=1, le=5000)) -> M.TaskCalcs:
    """What this run has finished so far, line by line, from its own checkpoint (`OUT/calcs.partial.jsonl`).

    `GET /tasks` gives `done`, `total` and `reused`, three numbers over the whole run. Per-candidate and per-pose
    progress was derived in the browser from them, which is arithmetic over an average rather than a fact: a run
    whose first candidate has six poses and whose second has two is not half done when half its SCFs are. These are
    the lines themselves, so a panel can say which candidate is being measured now and which poses are left.

    `present` is False with a reason when there is nothing to read: the task is not a run, it has not written its
    first line yet, or it finished and deleted the checkpoint. A finished run's lines are in its record rather than
    here, so this says which of those it is instead of answering an empty list to all of them.

    The tail, oldest first, bounded by `lines`. A line that will not parse is skipped and counted in `torn`: a
    write cut short by a kill is a torn line, not a crash, but silently showing fewer lines would hide it.
    """
    q = ports(request).task_queue
    t = q.get(task_id)
    if t is None:
        raise HTTPException(status_code=404, detail=f"no task {task_id}")
    d = dict(t.to_dict() if hasattr(t, "to_dict") else t)
    out = out_dir_of(list(d.get("command") or []), d.get("cwd") or "")
    if out is None:
        return M.TaskCalcs(present=False, reason="this task is not a run, so it has no checkpoint of SCF lines")
    path = out / PARTIAL
    if not path.is_file():
        done = d.get("status") in ("done", "failed", "cancelled")
        return M.TaskCalcs(
            present=False,
            reason=(
                "this run finished and deleted its checkpoint; its SCF lines are in its record"
                if done
                else "this run has not written its first SCF line yet"
            ),
        )
    rows, torn = [], 0
    for text in read_tail(path, lines).splitlines():
        if not text.strip():
            continue
        try:
            r = json.loads(text)
        except ValueError:  # a write cut short by a kill: skipped and counted, never reported as a crash
            torn += 1
            continue
        if not isinstance(r, dict):
            torn += 1
            continue
        rows.append(
            M.TaskCalc(
                candidate=_text(r.get("candidate")),
                pose=_whole(r.get("pose")),
                leg=_text(r.get("leg")),
                rung=_whole(r.get("rung")),
                seconds=_number(r.get("seconds")),
                converged=bool(r["converged"]) if "converged" in r else None,
                # only a leg served from the store carries `reused_from`, so this is the line's own answer
                served="reused_from" in r,
            )
        )
    return M.TaskCalcs(present=True, calcs=rows, torn=torn)


def _text(v: Any) -> str | None:
    return None if v is None else str(v)


def _whole(v: Any) -> int | None:
    try:
        return int(v)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _number(v: Any) -> float | None:
    try:
        f = float(v)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return f if f == f else None  # a NaN second is not a duration; JSON has no NaN either


@router.post("/tasks/{task_id}/cancel", response_model=M.Task)
def cancel_task(request: Request, task_id: str) -> M.Task:
    q = ports(request).task_queue
    try:
        q.cancel(task_id)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=f"no task {task_id}") from e
    t = q.get(task_id)
    if t is None:
        raise HTTPException(status_code=404, detail=f"no task {task_id}")
    return _task(request, t)


# ---------------------------------------------------------------------------------------------------- catalog


@router.get("/catalog", response_model=M.CatalogOut)
def get_catalog() -> dict[str, Any]:
    """`catalog_json()` plus, per method, the quantity it measures, its phase and rigour. Rigour orders methods only
    within one quantity (`Method.comparable_rigour`), so the palette groups by quantity and never draws one ladder."""
    out = catalog_json()
    for key, m in catalog().items():
        if key in out["methods"]:
            out["methods"][key].update(quantity=m.quantity, phase=m.phase, rigour=m.rigour)
    return out


@router.get("/provisional", response_model=M.Provisional)
def provisional(smiles: str) -> M.Provisional:
    """The provisional parent conformer: atoms in `Chem.AddHs` order, the order `[[pocket.site]]` indexes."""
    if Chem.MolFromSmiles(smiles) is None:
        raise HTTPException(status_code=400, detail=f"unparseable SMILES {smiles!r}")
    symbols, xyz = provisional_pose(smiles)
    mol = mol_with_h(smiles)
    add_pose_conformer(mol, xyz)
    AllChem.AssignStereochemistryFrom3D(mol)  # ty: ignore[unresolved-attribute]
    return M.Provisional(smiles=smiles, symbols=list(symbols), molblock=Chem.MolToMolBlock(mol))


@router.get("/methods/{key}")
def get_method(key: str) -> dict[str, Any]:
    try:
        return catalog_json()["methods"][method(key).key]
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e).strip("'\"")) from e


# ---------------------------------------------------------------------------------------------------- structure


def _origin(text: str, provider_kind: str | None) -> str:
    if provider_kind in ("EXPERIMENTAL", "PREDICTED"):
        return provider_kind
    head = text[:4000].upper()
    if "ALPHAFOLD" in head:
        return "PREDICTED"
    if any(line.startswith("EXPDTA") for line in text.splitlines()[:200]):
        return "EXPERIMENTAL"
    return "UNKNOWN (no EXPDTA record and no provider metadata)"


def _describe(request: Request, source: str, text: str, res: Any = None) -> M.StructureInfo:
    """Hash, origin and HETATM residues of a structure, remembered so its file can be served to the viewer."""
    data = text.encode()
    sha = hashlib.sha256(data).hexdigest()
    dropped: list[str] = []
    n_atoms = 0
    for line in text.splitlines():
        if line.startswith(("ATOM", "HETATM")):
            n_atoms += 1
        if line.startswith("HETATM"):
            name = line[17:21].strip()
            if name and name not in dropped:
                dropped.append(name)
    if n_atoms == 0:
        raise HTTPException(status_code=400, detail=f"{source}: no ATOM or HETATM records; is this a PDB file?")
    ports(request).structures[sha] = text
    check = check_pdb(text)
    return M.StructureInfo(
        source=source,
        sha256=sha,
        origin=_origin(text, getattr(res, "kind", None)),
        license=getattr(res, "license_id", None),
        attribution=getattr(res, "attribution", None),
        mean_plddt=getattr(res, "mean_plddt", None),
        dropped=dropped,
        n_atoms=n_atoms,
        file_url=f"/api/structure/{sha}.pdb",
        chains=check.chains,
        n_hetatm=check.n_hetatm,
        missing_residues=check.missing_residues,
        possible_gaps=check.possible_gaps,
        warnings=check.warnings,
    )


@router.post("/structure", response_model=M.StructureInfo)
def open_structure(request: Request, body: M.StructureRequest) -> M.StructureInfo:
    """Open a local .pdb path, a PDB id or a UniProt accession. Network sources need allow_network."""
    src = ports(request).structure_source
    looks_like_path = "/" in body.source or body.source.lower().endswith((".pdb", ".ent", ".cif"))
    source = body.source
    if looks_like_path and body.pipeline is not None and not Path(source).is_absolute():
        try:
            source = str(Path(ports(request).pipeline_store.get(body.pipeline).folder) / source)
        except (KeyError, ValueError) as e:
            raise HTTPException(status_code=404, detail=f"no pipeline {body.pipeline}") from e
    if looks_like_path and not Path(source).is_file():
        raise HTTPException(status_code=400, detail=f"no such file: {body.source}")
    try:
        res = src.fetch_result(source, allow_network=body.allow_network)
    except PermissionError as e:
        raise HTTPException(status_code=400, detail=f"{body.source}: needs network access, which is off ({e})") from e
    except (OSError, ValueError) as e:
        raise HTTPException(status_code=400, detail=f"{body.source}: {e}") from e
    if res is None:
        raise HTTPException(status_code=400, detail=f"{body.source}: no such file, and not a fetchable id")
    return _describe(request, body.source, res.text, res)


@router.post("/structure/text", response_model=M.StructureInfo)
def open_structure_text(request: Request, body: M.StructureText) -> M.StructureInfo:
    """A structure dropped into the browser: it has a name and contents, but no path the server can read."""
    return _describe(request, body.name, body.text)


@router.get("/structure/{sha}.pdb")
def structure_file(request: Request, sha: str) -> Response:
    text = ports(request).structures.get(sha)
    if text is None:
        raise HTTPException(status_code=404, detail=f"no opened structure {sha}")
    return Response(content=text, media_type="chemical/x-pdb")
