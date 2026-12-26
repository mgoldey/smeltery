"""`smeltery new`: start a pipeline from one that exists, and change it in the same command.

    smeltery new my-dyes --from azo-dyes                                   # a prebuilt, by name
    smeltery new my-dyes --from azo-dyes --set excited_states.target_nm=600
    smeltery new rescore --from azo-dyes --candidates-from RUN_DIR --top 4 \\
        --set excited_states.preset=tda-camb3lyp-svp                       # the best 4, by a better method
    smeltery new next --from my-dyes/ --candidates-from LOOP_DIR --top 6   # an active-learning loop's best 6
    smeltery new --list                                                    # the prebuilts, with what each needs

`--from` is an example's name (a prebuilt, or a workflow's: docs/workflows.md), a pipeline folder or a `.toml`. The new
folder gets its `pipeline.toml` (comments and layout kept: every edit is made in the text, `smeltery.config_text`) and
the input files it reads (a reference table, a pocket), never an old run. Then:

* `--set KEY=VALUE` (repeatable) sets one dotted key; VALUE is read as TOML (`600`, `true`, `"x"`), else as a string.
* `--candidates-from` replaces the analogues by those of a finished `smeltery run` (its folder or run record) or of an
  `smeltery al run` loop folder, best first; `--top N` keeps the best N. The parent stays: a run of analogues is
  always measured against its parent.
* `--add NAME=SMILES` / `--drop NAME` (repeatable) edit the candidate list by hand.

The new config is checked as `smeltery run` would check it, and the command to run it is printed. Nothing runs.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tomllib
from pathlib import Path

from . import workflows
from .config import ConfigError, load_config
from .config_text import set_value
from .workflows import kind_of as workflow_kind

#: Files of a source folder that are not inputs of the pipeline: its runs and its gallery entry.
NOT_INPUTS = {"run", "imported", "about.md", "gallery.toml", "config.toml", "inputs", "__pycache__"}


class NewRefused(ValueError):
    """The pipeline cannot be made as asked; the message says why."""


def _prebuilt_names() -> list[str]:
    from .bench.adapters import prebuilt_source

    return prebuilt_source.ordered_names()


def _workflow_examples() -> dict:
    """{name: folder} of the workflow examples smeltery ships (smeltery.workflows, docs/workflows.md)."""
    from importlib import resources

    root = resources.files("smeltery.workflows").joinpath("examples")
    return {d.name: d for d in sorted(root.iterdir(), key=lambda d: d.name) if d.joinpath("pipeline.toml").is_file()}


def _source(src: str) -> tuple[str, dict[str, bytes]]:
    """(pipeline.toml text, {relative path: bytes} of its input files) for a prebuilt name, folder or .toml."""
    p = Path(src)
    if p.is_file() and p.suffix == ".toml":
        folder, text = p.parent, p.read_text(encoding="utf-8")
    elif p.is_dir() and (p / "pipeline.toml").is_file():
        folder, text = p, (p / "pipeline.toml").read_text(encoding="utf-8")
    elif p.is_dir() and (p / "config.toml").is_file() and any(p.glob("run-*.json")):
        # a run folder: the config it ran, which names its inputs as staged under inputs/
        text = (p / "config.toml").read_text(encoding="utf-8")
        files = {f.relative_to(p).as_posix(): f.read_bytes() for f in sorted((p / "inputs").rglob("*")) if f.is_file()}
        return text, files
    elif p.is_dir() and (p / "config.toml").is_file():  # a Bench workspace pipeline (ROOT/pipelines/NAME)
        folder, text = p, (p / "config.toml").read_text(encoding="utf-8")
    else:
        from .bench.adapters import prebuilt_source

        examples = _workflow_examples()
        if src in examples:
            files = {f.name: f.read_bytes() for f in examples[src].iterdir() if f.is_file()}
            text = files.pop("pipeline.toml").decode("utf-8")
            return text, {n: b for n, b in files.items() if n not in NOT_INPUTS}
        if src not in prebuilt_source.names():
            known = ", ".join([*_prebuilt_names(), *examples])
            raise NewRefused(f"--from {src!r} is not a pipeline folder, a .toml or an example ({known})")
        files = {
            rel: node.read_bytes() for rel, node in prebuilt_source.copy_plan(src).items() if not rel.startswith("run/")
        }
        return prebuilt_source.config_text(src), files
    files = {}
    if folder.is_dir():
        for f in sorted(folder.rglob("*")):
            rel = f.relative_to(folder)
            if (
                f.is_file()
                and rel.parts[0] not in NOT_INPUTS
                and f.name not in ("pipeline.toml", "config.toml")
                and not f.name.startswith("run-")
            ):
                files[rel.as_posix()] = f.read_bytes()
    return text, files


def ranked_candidates(src: str) -> list[tuple[str, str, float]]:
    """(name, SMILES, score) best first, from a run folder or record (its paired ddE: lower is better; the parent is
    left out) or an `smeltery al run` loop folder (every scored molecule, by the loop's own score)."""
    p = Path(src)
    manifest = p / "al-manifest.json"
    if manifest.is_file():
        m = json.loads(manifest.read_text(encoding="utf-8"))
        seen: dict[str, tuple[str, str, float]] = {}
        for it in m.get("iterations", []):
            for c in it.get("candidates", []):
                if c.get("score") is None or c["smiles"] in seen:
                    continue
                seen[c["smiles"]] = (c["name"], c["smiles"], float(c["score"]))
        return sorted(seen.values(), key=lambda t: t[2])
    records = [p] if p.is_file() else sorted(p.glob("run-*.json"))
    if not records:
        raise NewRefused(f"--candidates-from {src!r} holds no run record (run-*.json) and no al-manifest.json")
    rec = json.loads(records[0].read_text(encoding="utf-8"))
    cands, ddE = rec["inputs"]["candidates"], rec["results"]["paired_ddE"]
    return sorted(((n, cands[n], float(d["mean"])) for n, d in ddE.items()), key=lambda t: t[2])


def _value(raw: str):
    try:
        return tomllib.loads(f"v = {raw}")["v"]
    except tomllib.TOMLDecodeError:
        return raw


def make(
    out: Path,
    src: str,
    sets: list[str] = (),
    candidates_from: str | None = None,
    top: int | None = None,
    add: list[str] = (),
    drop: list[str] = (),
    filename: str = "pipeline.toml",
) -> tuple[Path, list[str]]:
    """Write the new pipeline folder; return its config file (`filename`: Bench workspaces keep `config.toml`) and
    what was changed, one line each."""
    if out.exists() and any(out.iterdir()):
        raise NewRefused(f"{out} exists and is not empty; pick a new folder")
    text, files = _source(src)
    cfg = tomllib.loads(text)
    did = [f"from {src}"]
    for s in sets:
        key, eq, raw = s.partition("=")
        if not eq or not key:
            raise NewRefused(f"--set {s!r}: write KEY=VALUE, e.g. excited_states.target_nm=600")
        text = set_value(text, key.strip(), _value(raw.strip()))
        did.append(f"set {key.strip()} = {raw.strip()}")
    cands = dict(tomllib.loads(text).get("candidates", {}))
    parent = cfg.get("parent")
    if candidates_from is not None:
        ranked = [r for r in ranked_candidates(candidates_from) if r[0] != parent and r[1] != cands.get(parent)]
        if top is not None:
            ranked = ranked[:top]
        cands = (
            {parent: cands[parent], **{n: s for n, s, _ in ranked}} if parent in cands else {n: s for n, s, _ in ranked}
        )
        did.append(
            f"candidates: the parent and {len(ranked)} from {candidates_from}" + (f", best {top}" if top else "")
        )
    elif top is not None:
        raise NewRefused("--top ranks the candidates of --candidates-from; give that too")
    for a in add:
        name, eq, smi = a.partition("=")
        if not eq:
            raise NewRefused(f"--add {a!r}: write NAME=SMILES")
        cands[name.strip()] = smi.strip()
        did.append(f"added {name.strip()}")
    for d in drop:
        if d == parent:
            raise NewRefused(f"--drop {d}: that is the parent; every analogue is measured against it")
        if cands.pop(d, None) is None:
            raise NewRefused(f"--drop {d}: no such candidate")
        did.append(f"dropped {d}")
    if cands != tomllib.loads(text).get("candidates", {}):
        from .config_text import apply

        new = tomllib.loads(text)
        new["candidates"] = cands
        text = apply(text, new)
    cut = tomllib.loads(text).get("cut", {})
    analogues = len(cands) - (parent in cands)
    if isinstance(cut.get("keep"), int) and cut["keep"] > analogues:
        text = set_value(text, "cut.keep", analogues)
        did.append(f"cut.keep lowered to {analogues}: there are only {analogues} analogues")
    out.mkdir(parents=True, exist_ok=True)
    for rel, data in files.items():
        (out / rel).parent.mkdir(parents=True, exist_ok=True)
        (out / rel).write_bytes(data)
    path = out / filename
    path.write_text(text, encoding="utf-8")
    try:
        cfg = load_config(path)
        if (kind := workflow_kind(cfg)) is not None:  # its input files too, as `smeltery run --plan` reads them
            workflows.module(kind).build(cfg)
        if "excited_states" in cfg:  # what `smeltery run --plan` checks too: the reference file, no circularity
            from .excited_run import build

            build(cfg)
    except ConfigError as e:
        shutil.rmtree(out)
        raise NewRefused(f"the new pipeline does not check: {e}") from None
    return path, did


def _list() -> str:
    from .bench.adapters import prebuilt_source
    from .bench.verdict import verdict_of

    lines = []
    for name in _prebuilt_names():
        about = prebuilt_source.about(name)
        rec = prebuilt_source.example_record(name)
        state = verdict_of(rec).state if rec else "no example run"
        lines.append(f"{name:22s} {state:10s} {about[1] if len(about) > 1 else ''}")
    for name, folder in _workflow_examples().items():
        first = folder.joinpath("about.md").read_text(encoding="utf-8").splitlines()[0]
        lines.append(f"{name:22s} {'workflow':10s} {first}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="smeltery new", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument(
        "out", nargs="?", help="the new pipeline folder (must not exist, or be empty); with --bench, its name"
    )
    ap.add_argument(
        "--bench",
        metavar="ROOT",
        nargs="?",
        const="",
        default=None,
        help="put it in a Bench workspace as pipeline OUT (ROOT, default $SMELTERY_BENCH_ROOT or Bench's own), where "
        "Bench lists, edits and runs it",
    )
    ap.add_argument("--from", dest="src", help="a prebuilt name, a pipeline folder or a .toml")
    ap.add_argument("--set", dest="sets", action="append", default=[], metavar="KEY=VALUE")
    ap.add_argument("--candidates-from", help="a run folder or record, or an `smeltery al run` loop folder")
    ap.add_argument("--top", type=int, help="keep the best N of --candidates-from")
    ap.add_argument("--add", action="append", default=[], metavar="NAME=SMILES")
    ap.add_argument("--drop", action="append", default=[], metavar="NAME")
    ap.add_argument("--list", action="store_true", help="list the prebuilt pipelines and exit")
    a = ap.parse_args(argv)
    if a.list:
        print(_list())
        return 0
    if not a.out or not a.src:
        ap.error("give the new folder and --from (or --list)")
    out, filename = Path(a.out), "pipeline.toml"
    if a.bench is not None:
        import re

        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", a.out):
            ap.error("a Bench pipeline name is lower case letters, digits, - and _")
        root = Path(a.bench) if a.bench else _bench_root()
        out, filename = root / "pipelines" / a.out, "config.toml"
    try:
        path, did = make(out, a.src, a.sets, a.candidates_from, a.top, a.add, a.drop, filename=filename)
    except NewRefused as e:
        print(f"smeltery new: {e}", file=sys.stderr)
        return 2
    print(f"wrote {path}")
    for d in did:
        print(f"  {d}")
    if a.bench is not None:
        print(f"\nin Bench: open the workspace ({out.parent.parent}) and pick pipeline {a.out}, or run it here:")
    print(f"\nrun it:   smeltery run {path} --out {path.parent / 'run'}")
    print(f"or edit:  {path}   (smeltery run {path} --plan checks it without computing)")
    return 0


def _bench_root() -> Path:
    """Where `smeltery bench` with no ROOT serves from."""
    from .bench.adapters.workspace_root import default_root

    return Path(default_root())
