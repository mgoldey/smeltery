"""`smeltery cache`: see what the stage store holds, carry it across an upgrade, and bound it.

The store was invisible from the command line: there was no way to ask how large it is, what is in it, why a stage
was not reused, or to throw an entry away. In something people install that is not a detail, because a cache nobody
can see is a cache nobody trusts.

* `status` -- what the store holds, by stage and by outcome, and whether each entry is keyed by the code that ran
  (traced) or by the whole package. It also prints this install's engine builds, which are what a new entry keys on.
* `adopt` -- carry entries made under the whole-package key over to traced keys, with no recomputation
  (`smeltery.reuse.adopt_stages` states exactly how far that is sound, and what it cannot do).
* `prune` -- delete the entries a lookup will never serve: the ones whose outcome is not a measurement.
* `drop` -- delete one entry by key, or every entry of one stage.

Nothing here computes anything, and nothing here invents an entry.
"""

from __future__ import annotations

import argparse
import collections
import sys
from pathlib import Path

from .reuse import OK, STORE_DIR, StageStore, adopt_stages, store_for


def _n(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def _store(where: str | None) -> StageStore:
    """The store named on the command line, else `$SMELTERY_STAGE_CACHE`, else a workspace's own `.smeltery/stages`."""
    if where is not None:
        p = Path(where).expanduser()
        return StageStore(p / STORE_DIR if (p / STORE_DIR).is_dir() else p)
    got = store_for(None)
    if got is None:
        raise SystemExit("no stage store: give a directory, or set SMELTERY_STAGE_CACHE")
    return got


def _rows(store: StageStore) -> list:
    out = list(store.all_entries())
    legs = StageStore(store.root / "scf")
    if legs.root.is_dir():
        out += list(legs.all_entries())
    return out


def status(store: StageStore) -> int:
    from . import engines

    rows = _rows(store)
    if not rows:
        print(f"{store.root}: no entries")
    else:
        by_stage: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
        traced = 0
        for e in rows:
            by_stage[e.stage][e.outcome] += 1
            traced += e.code is not None
        print(
            f"{store.root}: {_n(len(rows), 'entry', 'entries')}, {traced} keyed by the code that ran, "
            f"{len(rows) - traced} by the whole package"
        )
        if len(rows) - traced:
            print("(`smeltery cache adopt` carries those over; until then they are reused only while smeltery is")
            print("unchanged, which is as strong as they have ever been)")
        for stage, counts in sorted(by_stage.items()):
            served = counts[OK]
            other = ", ".join(f"{n} {k}" for k, n in sorted(counts.items()) if k != OK)
            print(f"  {stage}: {served} served" + (f", {other} (kept, never served)" if other else ""))
    print("\nengine builds a new entry keys on:")
    for name in engines.known():
        ident = engines.identity(name)
        what = ident.get("sha256") or ident.get("commit") or ident.get("version") or "-"
        print(f"  {name}: {str(what)[:16]}  {ident.get('provenance')}")
    return 0


def adopt(store: StageStore, dry_run: bool) -> int:
    rep = adopt_stages(store, dry_run=dry_run)
    verb = "would be adopted" if dry_run else "adopted"
    print(f"{_n(len(rep['adopted']), 'entry', 'entries')} {verb} ({rep['stages']} stages, {rep['legs']} SCF legs)")
    print(f"{rep['already']} already keyed by the code that ran")
    if rep["skipped"]:
        print(f"{_n(len(rep['skipped']), 'entry', 'entries')} not adopted:")
        for row in rep["skipped"][:20]:
            print(f"  {row['key'][:12]}: {row['why']}")
    return 0


def prune(store: StageStore) -> int:
    """Delete what a lookup refuses to serve. A non-terminal entry is a real result and is reported until then."""
    gone = 0
    for root in (store, StageStore(store.root / "scf")):
        if not root.root.is_dir():
            continue
        for e in list(root.all_entries()):
            if e.terminal:
                continue
            path = root.path(e.key) if e.code is None else root.traced_path(e.key, e.code)
            try:
                path.unlink()
                gone += 1
            except OSError as err:
                print(f"warning: {path} not removed: {err}", file=sys.stderr)
    print(f"{_n(gone, 'non-terminal entry', 'non-terminal entries')} removed")
    return 0


def drop(store: StageStore, key: str | None, stage: str | None) -> int:
    gone = 0
    for root in (store, StageStore(store.root / "scf")):
        if not root.root.is_dir():
            continue
        for e in list(root.all_entries()):
            if (key is not None and e.key != key) or (stage is not None and e.stage != stage):
                continue
            path = root.path(e.key) if e.code is None else root.traced_path(e.key, e.code)
            try:
                path.unlink()
                gone += 1
            except OSError as err:
                print(f"warning: {path} not removed: {err}", file=sys.stderr)
    print(f"{_n(gone, 'entry', 'entries')} removed")
    return 0


def main(argv: list[str] | None = None) -> int:
    where = argparse.ArgumentParser(add_help=False)  # accepted before or after the subcommand
    where.add_argument("--store", default=None, help="the store, or a workspace holding one (env SMELTERY_STAGE_CACHE)")
    ap = argparse.ArgumentParser(prog="smeltery cache", description=__doc__.splitlines()[0], parents=[where])
    sub = ap.add_subparsers(dest="what", required=True)
    sub.add_parser("status", help="what the store holds, and the engine builds a new entry keys on", parents=[where])
    ad = sub.add_parser(
        "adopt", help="carry whole-package entries over to traced keys; computes nothing", parents=[where]
    )
    ad.add_argument("--dry-run", action="store_true", help="say what would be adopted and change nothing")
    sub.add_parser("prune", help="delete the entries a lookup will never serve (not a measurement)", parents=[where])
    dr = sub.add_parser("drop", help="delete one entry, or every entry of one stage", parents=[where])
    one = dr.add_mutually_exclusive_group(required=True)
    one.add_argument("--key", help="the entry's key")
    one.add_argument("--stage", help="every entry of this stage")
    args = ap.parse_args(sys.argv[2:] if argv is None else argv)
    store = _store(args.store)
    if args.what == "status":
        return status(store)
    if args.what == "adopt":
        return adopt(store, args.dry_run)
    if args.what == "prune":
        return prune(store)
    return drop(store, args.key, args.stage)
