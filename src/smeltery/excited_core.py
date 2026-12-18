"""The core run record (`attestation.run/1`) of an excited-state screen iteration.

`excited_screen.ExcitedScreen` writes `run-<digest12>.json` (`smeltery.excited-screen/1`) and `excited.jsonl` into an
iteration directory. The pocket funnel's record converter (`core_record.write_core`) cannot describe that: it reads a
funnel's `cut`, `funnel` and `tiers`, which a ligand-only excited screen does not have. This module is the other
converter. It writes `attestation/digests.json` and `attestation/run.json` beside the screen's record, through
attestation-schema's own writer, so `attest runs scan` finds the iteration and the loop manifest's
`core_record_sha256` is the record's real digest instead of `null`.

What the record states, and from where:

* identity: `run_id` is the record's digest (its file name), `family` the loop (`al:<loop>`), `arm` the iteration's
  arm, `code` smeltery's own identity and `dependencies` ferric, Python, RDKit and NumPy, measured in this process
  (the process that ran the calculations) with ferric's own build stamp where it has one.
* config: the screen as the loop states it, `{"screen": <ExcitedScreen.identity()>}`: the level of theory and every
  setting that moves a label. The campaign config of a funnel run does not exist here.
* data: the screen's run record and `excited.jsonl` (role output), then the digest manifest.
* metrics, final values only, what a value is about in `labels`: per labelled molecule (`labels.molecule`) and per
  quantity the tier produces, `<quantity>.mean`, `<quantity>.sem` and `<quantity>.n` (unit from the record; `n` is a
  count); `screen.labelled` and `screen.failed` counts. An unlabelled molecule contributes `<quantity>.n = 0` only.
  A named arm also gets the label-free `best_<quantity>` and `mean_<quantity>` that `attest runs compare` ranks on,
  but only when the objective is min or max: "best" for a target-value objective is the distance to the target, which
  is not a min or a max of the label, so no arm metric is invented for it.
* seeds: the conformer-embedding seed (`{"conformers": seed}`), the only random choice the tier makes.

What it does not state: the per-conformer excitations are in `excited.jsonl`, not in the record (a record carries
final scalars); and the run is not a campaign job, so there is no job state, heartbeat or stage store to reference.
"""

from __future__ import annotations

import hashlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from . import core_record as cr

try:
    import attestation_schema as _schema
    from attestation_schema import layout as _layout
except ImportError:  # the optional `attestation` extra is not installed
    _schema = None
    _layout = None


def _timestamp(text: object) -> str | None:
    """The screen's `%Y-%m-%dT%H:%M:%SZ` stamp, spelled the way the core record accepts."""
    if not isinstance(text, str) or _schema is None:
        return None
    try:
        return _schema.format_timestamp(datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC))
    except ValueError:
        return None


def metrics(legacy: dict, quantities: list[str]) -> list[dict]:
    """The record's metrics (module docstring). `quantities` is the tier's QUANTITIES, in order."""
    results = legacy.get("results") or {}
    units = results.get("units") or {}
    ligands = list(legacy.get("ligands") or {})
    failures = legacy.get("failures") or {}
    out: list[dict] = []
    for q in quantities:
        block = results.get(q) or {}
        unit = units.get(q)
        for name in [n for n in ligands if n in block] + sorted(n for n in block if n not in ligands):
            m = block[name]
            label = {"molecule": str(name)}
            for key, direction, u in (("mean", None, unit), ("sem", None, unit), ("n", None, None)):
                if cr._number(m.get(key)):
                    out.append(cr._metric(f"{q}.{key}", m[key], direction, u, label))
    out.append(cr._metric("screen.labelled", len(ligands) - len(failures), None))
    out.append(cr._metric("screen.failed", len(failures), None))
    return out


def core_fields(
    legacy: dict,
    *,
    record_name: str,
    record_sha256: str,
    records_name: str | None,
    records_sha256: str | None,
    manifest: dict,
    producer: dict,
    dependencies: list[dict],
    quantities: list[str],
    run_id: str,
    arm_quantity: str | None = None,
    arm_direction: str | None = None,
) -> dict:
    """The core record as plain JSON for one finished screen record. Pure: no clock, no environment."""
    arm = legacy.get("arm")
    settings = legacy.get("settings") or {}
    seed = settings.get("seed")
    seeds = {"conformers": seed} if isinstance(seed, int) and not isinstance(seed, bool) else None
    data = [{"name": record_name, "sha256": record_sha256, "role": "output"}]
    if records_name and records_sha256:
        data.append({"name": records_name, "sha256": records_sha256, "role": "output"})
    results = legacy.get("results") or {}
    arm_rows: list[dict] = []
    if arm is not None and arm_quantity is not None and arm_direction in ("min", "max"):
        arm_rows = cr.arm_metrics(results, arm_quantity, arm_direction)
    ext = {
        "screen": legacy.get("screen"),
        "legacy_schema_version": legacy.get("schema"),
        "method_tier": legacy.get("method_tier"),
        "settings": settings,
        "failures": legacy.get("failures") or {},
        "host": legacy.get("host"),
        "started_utc": legacy.get("started_at"),
    }
    return {
        "schema": _schema.SCHEMA if _schema else "attestation.run/1",
        "run_id": run_id,
        "family": legacy.get("campaign"),
        "arm": arm,
        "status": "complete",
        "started_at": _timestamp(legacy.get("started_at")),
        "finished_at": _timestamp(legacy.get("finished_at")),
        "producer": producer,
        "code": cr._code(legacy.get("smeltery"), legacy.get("smeltery_version")),
        "config": {"screen": {k: legacy.get(k) for k in ("screen", "method_tier", "settings")}},
        "data": [*data, manifest],
        "metrics": metrics(legacy, quantities) + arm_rows,
        "history": None,
        "seeds": seeds,
        "dependencies": dependencies,
        "ext": {"smeltery": ext, **(legacy.get("ext") or {})},
    }


def write_core(
    record_path: str | Path,
    *,
    quantities: list[str],
    live: bool = True,
    overwrite: bool = False,
    arm_quantity: str | None = None,
    arm_direction: str | None = None,
) -> Path:
    """Write `attestation/digests.json` then `attestation/run.json` beside the screen's record; return run.json.

    An existing core record is refused unless `overwrite` (a finished record is never re-stamped: its bytes are what
    other readers hash). `live`: dependencies are measured in this process (`core_record.live_dependencies`), which
    is right for the process that just ran the screen; otherwise only what the record says."""
    cr._require()
    record_path = Path(record_path)
    run_dir = record_path.parent
    raw = record_path.read_bytes()
    legacy = json.loads(raw)
    if legacy.get("schema") != "smeltery.excited-screen/1":
        raise ValueError(f"{record_path} is not an excited-screen record (schema {legacy.get('schema')!r})")
    target = _schema.record_path(run_dir)
    if target.exists() and not overwrite:
        raise FileExistsError(f"{target} exists; pass overwrite to replace it")
    target.unlink(missing_ok=True)  # the manifest is refused while a record exists
    records_name = legacy.get("records")
    records_sha = None
    if records_name and (run_dir / records_name).is_file():
        records_sha = hashlib.sha256((run_dir / records_name).read_bytes()).hexdigest()
    else:
        records_name = None
    manifest = _layout.write_manifest(run_dir)
    run_id = record_path.stem.removeprefix("run-")
    fields = core_fields(
        legacy,
        record_name=record_path.name,
        record_sha256=hashlib.sha256(raw).hexdigest(),
        records_name=records_name,
        records_sha256=records_sha,
        manifest={"name": manifest.name, "sha256": manifest.sha256, "role": manifest.role},
        producer=cr.producer("smeltery" if live else "smeltery record-core"),
        dependencies=cr.live_dependencies(legacy) if live else cr.recorded_dependencies(legacy),
        quantities=quantities,
        run_id=run_id,
        arm_quantity=arm_quantity,
        arm_direction=arm_direction,
    )
    return _schema.write(_schema.from_dict(fields), run_dir, overwrite=overwrite)


def emit_core_record(record_path: str | Path, quantities: list[str], **kw) -> Path | None:
    """`write_core`, additive like `core_record.emit_core_record`: without the `attestation` extra it prints one
    notice, and a refusal is a warning, never the iteration's failure (the screen's record is the source of truth)."""
    if not cr.AVAILABLE:
        print(f"note: {cr.NOT_INSTALLED}", file=sys.stderr)
        return None
    try:
        return write_core(record_path, quantities=quantities, overwrite=True, **kw)
    except (OSError, ValueError) as e:  # a schema RecordError is a ValueError naming the field it refused
        print(f"warning: core record not written: {e}", file=sys.stderr)
        return None
