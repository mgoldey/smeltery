"""Copy the files a `smeltery run` config names into the run directory, so the run re-runs from there alone.

Also the hashes that say whether two configs stage, or pose, the same: `staged_sha256` (the config text staging would
write) and `poses_key` (everything upstream of the poses, files by content).
"""

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
import tomllib
from pathlib import Path

from smeltery import config_text
from smeltery.config import ConfigError, OutGuardRefused
from smeltery.methods import registry
from smeltery.record import file_sha256

#: Input files the config names outside any method's section: the decisions JSON (an input of the Ligands step) and the
#: generation JSON (`smeltery.generate.record`), so a run that read either re-runs from its own directory.
_OTHER_INPUT_PATHS: tuple[tuple[str, str], ...] = (("decisions", "file"), ("generation", "file"))


def input_paths() -> tuple[tuple[str, str], ...]:
    """(table, key) of every config value that may name an input file: each registration's `file_knobs` under its
    section (`smeltery.methods.registry()`, in catalog order), then the decisions file, then the workflows' own."""
    from . import workflows

    own = tuple((s.section, k) for s in registry().values() if s.section is not None for k in s.file_knobs)
    return own + _OTHER_INPUT_PATHS + workflows.input_paths()


def named_inputs(cfg: dict):
    """(table, key, value) for each `input_paths()` entry a parsed config sets to a string, in that order. Read
    lazily: a caller may replace `cfg[table][key]` as it goes."""
    for table, key in input_paths():
        value = cfg.get(table, {}).get(key) if isinstance(cfg.get(table), dict) else None
        if isinstance(value, str):
            yield table, key, value


def __getattr__(name: str):
    if name == "INPUT_PATHS":  # derived on every read, so a registration made later is staged
        return input_paths()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


MANIFEST = "inputs/manifest.json"


def _manifest(out_dir: Path) -> dict[str, dict]:
    try:
        return json.loads((Path(out_dir) / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def stage_fetched(text: str, spec: str, name: str, out_dir: Path, fetched_from: str | None = None) -> dict | None:
    """Copy a structure fetched from the network into `out_dir/inputs/<sha256>/<name>`, as a staged input.

    `stage_inputs` can only stage what is already a file, so a `[structure] spec` that is a PDB id or an AFDB
    accession is left alone: there is nothing on disk to copy at staging time. The bytes arrive later, when the
    structure stage fetches them, and until now they were not kept. What was kept was the cleaned receptor, which
    is not the same thing: re-running from it would skip the chain selection and the cleaning that produced it.

    So the source text is staged here, after the fetch, under the same `inputs/<sha256>/<basename>` layout and in
    the same manifest, and `find_fetched` reads it back. That is what lets a run whose structure was an id re-run
    from its own directory with no network, which is the difference between a record that says what ran and one
    that can run again.

    `fetched_from` is what the fetch itself called the structure (for RCSB, the download URL). It is kept beside
    the copy because the record's `inputs.structure.source` is that value, and the input digest hashes it: a re-run
    reading the copy has to present the same source, or it would hash to different inputs from the run it is
    reproducing, which is the one thing this staging exists to prevent.

    Returns the manifest entry ({source, sha256, copy}), or None when `out_dir` cannot be written.
    """
    digest = hashlib.sha256(text.encode()).hexdigest()
    rel = f"inputs/{digest}/{name}"
    dest = Path(out_dir) / rel
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.exists():
            dest.write_text(text, encoding="utf-8")
    except OSError:
        return None
    known = _manifest(out_dir)
    entry: dict = {"source": spec, "sha256": digest}
    if fetched_from and fetched_from != spec:
        entry["fetched_from"] = fetched_from
    known[rel] = entry
    manifest, body = Path(out_dir) / MANIFEST, json.dumps(known, indent=2, sort_keys=True)
    try:
        if not manifest.is_file() or manifest.read_text(encoding="utf-8") != body:
            manifest.write_text(body, encoding="utf-8")
    except OSError:
        return None
    return {**entry, "copy": rel}


def find_fetched(spec: str, out_dir: Path) -> tuple[Path, str] | None:
    """(the staged copy of structure `spec` in `out_dir`, what the fetch called it), or None.

    Matched on the manifest's `source`, which is the spec the copy was fetched for, and checked against the copy's
    own bytes before it is offered: a hash directory whose contents no longer hash to it is not the thing the run
    used, and serving it would be worse than fetching afresh.

    The second element is the original fetch's own name for the structure, so a re-run can present the source the
    first run recorded and therefore hash to the same inputs.
    """
    for rel, info in _manifest(out_dir).items():
        if info.get("source") != spec:
            continue
        p = Path(out_dir) / rel
        if not p.is_file():
            continue
        if info.get("sha256") and file_sha256(p) != info["sha256"]:
            continue
        return p, str(info.get("fetched_from") or spec)
    return None


def stage_inputs(text: str, config_dir: Path, out_dir: Path) -> tuple[str, dict[str, dict]]:
    """Copy each `input_paths()` value that names an existing file (relative paths resolve against `config_dir`, as
    `smeltery run` does) to `out_dir/inputs/<sha256>/<basename>` and return the config text with that value rewritten
    to the relative path `inputs/<sha256>/<basename>`, plus `{"pocket.file": {"source", "sha256", "copy"}, ...}`.
    A value that is not a file (a PDB id for `structure.spec`) is left alone and not listed.

    `out_dir/inputs/manifest.json` maps each copy to the source it was first staged from. A value that already names
    a copy inside `out_dir` (a config staged earlier, e.g. by Bench's Launch and then again by `smeltery run`) keeps
    that recorded source instead of becoming "inputs/<sha>/<name>", so the manifest is the one source of truth.

    The original basename is kept so every name the plan records (and therefore the input digest) is the same with
    and without staging; the contents stay addressed by the hash directory."""
    known = _manifest(out_dir)
    cfg = tomllib.loads(text)
    staged: dict[str, dict] = {}
    for table, key, value in named_inputs(cfg):
        p = Path(value)
        src = p if p.is_absolute() else Path(config_dir) / p
        if not src.is_file():
            continue
        digest = file_sha256(src)
        source = known.get(value, {}).get("source", value) if value == f"inputs/{digest}/{src.name}" else value
        rel = f"inputs/{digest}/{src.name}"
        dest = Path(out_dir) / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.exists():
            shutil.copyfile(src, dest)
        text = config_text.set_value(text, f"{table}.{key}", rel)
        staged[f"{table}.{key}"] = {"source": source, "sha256": digest, "copy": rel}
        known[rel] = {"source": source, "sha256": digest}
    if staged:  # rewritten only when it changes: re-staging an identical config touches nothing
        manifest, body = Path(out_dir) / MANIFEST, json.dumps(known, indent=2, sort_keys=True)
        if not manifest.is_file() or manifest.read_text(encoding="utf-8") != body:
            manifest.write_text(body, encoding="utf-8")
    check = tomllib.loads(text)  # set_value does not re-read its output
    for dotted, info in staged.items():
        table, key = dotted.split(".")
        if check.get(table, {}).get(key) != info["copy"]:
            raise config_text.ConfigTextError(f"{dotted} did not take the staged path {info['copy']!r}")
    return text, staged


def staged_sha256(text: str, config_dir: Path) -> str:
    """The sha256 of the config `stage_inputs` would write, computed by staging into a scratch directory: the staged
    text names each input by content (`inputs/<sha>/<name>`), not by OUT, so it is the same text OUT would get."""
    with tempfile.TemporaryDirectory(prefix="smeltery-stage-") as tmp:
        staged, _ = stage_inputs(text, Path(config_dir), Path(tmp))
    return hashlib.sha256(staged.encode()).hexdigest()


def record_naming(config: Path) -> Path | None:
    """A finished record beside `config` whose `results.config.sha256` is this file's bytes, or None.

    A record says which config it ran with by hashing the copy staged next to it, so replacing those bytes leaves
    the record pointing at a config that never produced it. Nothing afterwards can tell: the hash in the record and
    the file on disk simply disagree, with no way to say which was the run. A record that cannot be read, or that
    names another file, is not one of these and is passed over rather than guessed about.
    """
    if not config.is_file():
        return None
    here = hashlib.sha256(config.read_bytes()).hexdigest()
    for rec in sorted(config.parent.glob("run-*.json")):
        try:
            got = json.loads(rec.read_text(encoding="utf-8")).get("results", {}).get("config", {})
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(got, dict) and got.get("file") == config.name and got.get("sha256") == here:
            return rec
    return None


def write_staged(text: str, config_dir: Path, out_dir: Path) -> tuple[Path, str, dict[str, dict]]:
    """Stage `text` into `out_dir` (`stage_inputs`) and write it as `out_dir/config.toml`, only when that file does not
    already hold exactly it (a live run reads it). Returns (that path, the staged text, the staged inputs). Whether
    anything may be written into `out_dir` at all is the caller's to decide first.

    Refused (OutGuardRefused) when it would replace a config whose bytes a finished record beside it names: the
    record's own account of what it ran would stop being true, and writing the same bytes again is not a change.
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    staged, inputs = stage_inputs(text, Path(config_dir), out_dir)
    dest = out_dir / "config.toml"
    if not dest.is_file() or dest.read_text(encoding="utf-8") != staged:
        if (rec := record_naming(dest)) is not None:
            raise OutGuardRefused(
                f"{dest} is the config {rec.name} says it ran with, and this would replace it; run in another "
                f"directory, or move {rec.name} aside if that record is not wanted"
            )
        dest.write_text(staged, encoding="utf-8")
    return dest, staged, inputs


def check_out_guard(out_dir: Path, staged_sha, temporal: bool = False) -> None:
    """Raise OutGuardRefused while a Temporal run is live in OUT (`smeltery.temporal_run.guard_out`); `--temporal`
    with the same staged config (`staged_sha`: its sha256, or a callable computing it) attaches instead."""
    from .temporal_run import guard_out

    why = guard_out(Path(out_dir), staged_sha, temporal)
    if why:
        raise OutGuardRefused(why)


def stage_config(config: Path, out_dir: Path, temporal: bool = False) -> tuple[Path, dict]:
    """Write OUT/config.toml with every input file copied under OUT/inputs/, and return its path and the record's
    `results.config` entry; the run then reads only from OUT. Refused (ConfigError) while a Temporal run is live in
    OUT, unless this is `--temporal` with the same staged config (it attaches). `smeltery run --out` and a campaign
    job's submit (`smeltery.jobs`) stage this way."""
    config = Path(config)
    try:
        text = config.read_text(encoding="utf-8")
    except OSError as e:
        raise ConfigError(f"cannot read {config}: {e}") from e
    try:
        tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"cannot read {config}: {e}") from e
    out_dir = Path(out_dir)
    # the guard first: nothing is written into an OUT whose Temporal run is live
    check_out_guard(out_dir, lambda: staged_sha256(text, config.resolve().parent), temporal)
    dest, staged, inputs = write_staged(text, config.resolve().parent, out_dir)
    return dest, {"file": "config.toml", "sha256": hashlib.sha256(staged.encode()).hexdigest(), "inputs": inputs}


# ---------------------------------------------------------------- which edits move the poses


def pose_sections() -> tuple[str, ...]:
    """The config sections that decide the poses; an edit outside them leaves every pose where it was: the sections
    of the methods on the input and geometry rungs (`smeltery.methods.registry()`), and the pipeline's own
    candidates, parent and decisions."""
    own = tuple(s.section for s in registry().values() if s.section is not None and s.rung in ("input", "geometry"))
    return (*own, "candidates", "parent", "decisions")


def poses_key(cfg: dict, base: Path) -> str:
    """A hash of everything upstream of the poses in a raw config (`tomllib` output). A file the config names is
    hashed by content, so a run's staged copy (`inputs/<sha>/name`) and the original path give the same key."""
    parts: dict = {}
    for sec in pose_sections():
        if sec in cfg:
            parts[sec] = json.loads(json.dumps(cfg[sec], sort_keys=True, default=str))
    for table, key, v in named_inputs(parts):
        f = Path(v) if Path(v).is_absolute() else Path(base) / v
        if f.is_file():
            parts[table][key] = {"sha256": file_sha256(f)}
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()
