"""The excited-state screen: what an active-learning iteration runs when the objective is a dye or quencher property.

`smeltery al run` scores each iteration's batch through the pocket funnel (`mcp.screening`), which has no excited-state
stage, so a `lambda_max_nm` objective had nothing to read. `ExcitedScreen` is the other screen: it runs the
`ExcitedStates` tier (vacuum or implicit solvent) on every ligand of the batch, with no target and no poses, and writes
the iteration's run directory in the shape the loop already reads:

    <iter dir>/run-<digest12>.json   the run record: `results` is `excited_record.results_block` for every quantity
                                     the tier produces, `{quantity: {name: {mean, sem, n}}, "units": {...}}`
    <iter dir>/excited.jsonl         one full `smeltery.excited/1` record per ligand (excitations, labels, provenance)

`al.run_loop(..., screener=ExcitedScreen(tier))` takes it in place of the funnel. What it is not:

* It is not a campaign job. It runs in the loop's process, so the job backend's ceiling, `cancel` and stage store do
  not apply to it; a per-molecule disk cache (`cache_dir`) is its only reuse (the reference is computed once per loop,
  and an interrupted iteration does not recompute the molecules it finished).
* It writes no attestation core record: that record's data model is the pocket funnel's (cut, funnel, tiers), and the
  loop manifest's `core_record_sha256` is `None` for these iterations. The run record names the tier, its settings,
  the ferric and smeltery versions, so the labels are traceable, but `attest runs` has nothing to read.
* It is unpriced: `predicted_cpu_h` is `None`, so a loop with a `--budget` refuses to start (it cannot show it is
  under budget) rather than guess a cost for a method whose price depends on the molecule.
* A molecule the tier fails on (no conformer embeds, SCF or response does not converge) is recorded with the reason,
  `n = 0` and null labels, and the loop goes on; a batch where every molecule fails ends the iteration `failed`.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import excited_record as er
from .excited import QUANTITIES, ExcitedStateError, ExcitedStates
from .model import Candidate

SCHEMA = "smeltery.excited-screen/1"
RECORD_GLOB = "run-*.json"
RECORDS_FILE = "excited.jsonl"


class ExcitedScreenError(Exception):
    """The screen could not produce an iteration (every molecule failed, or the run directory is not its own)."""


@dataclass
class ScreenOutcome:
    """What `ExcitedScreen.run` hands the loop: the iteration's terminal state and its record."""

    state: str  # "complete" | "failed"
    message: str
    record_path: Path | None = None
    failures: dict[str, str] = field(default_factory=dict)


def _canonical(smiles: str) -> str:
    from rdkit import Chem

    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        raise ValueError(f"unparseable SMILES: {smiles!r}")
    return Chem.MolToSmiles(mol)


def _json_bytes(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode()


class ExcitedScreen:
    """Runs `tier` on a `{name: smiles}` set and writes the iteration directory the loop reads (module docstring)."""

    def __init__(self, tier: ExcitedStates, *, cache_dir: str | Path | None = None, parent_smiles: str | None = None):
        self.tier = tier
        self.cache_dir = None if cache_dir is None else Path(cache_dir)
        self.parent_smiles = parent_smiles
        self._memory: dict[str, dict] = {}

    # ---- what the loop asks before it runs ---------------------------------------------------------------------

    def predicted_cpu_h(self, ligand_set: dict[str, str]) -> float | None:
        """None: an excited-state screen is not priced (module docstring)."""
        return None

    def identity(self) -> dict:
        """The screen as the loop manifest and the run record state it: the tier's level of theory and settings."""
        return {"screen": "excited-states", "method_tier": self.tier.method_tier(), "settings": self.tier.settings()}

    # ---- the per-molecule cache --------------------------------------------------------------------------------

    def _key(self, smiles: str) -> str:
        """Same molecule + same tier (level of theory and every setting that moves a label) -> same key."""
        return hashlib.sha256(_json_bytes([_canonical(smiles), self.identity()])).hexdigest()

    def _load(self, key: str) -> dict | None:
        if key in self._memory:
            return self._memory[key]
        if self.cache_dir is not None:
            path = self.cache_dir / f"{key[:24]}.json"
            try:
                rec = json.loads(path.read_text())
            except (OSError, ValueError):
                return None
            if rec.get("_key") == key:
                self._memory[key] = rec
                return rec
        return None

    def _store(self, key: str, rec: dict) -> None:
        rec = {**rec, "_key": key}
        self._memory[key] = rec
        if self.cache_dir is not None:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            tmp = self.cache_dir / f".{key[:24]}.tmp"
            tmp.write_text(json.dumps(rec, sort_keys=True))
            tmp.replace(self.cache_dir / f"{key[:24]}.json")

    # ---- one molecule ------------------------------------------------------------------------------------------

    def _failed_record(self, name: str, smiles: str, reason: str) -> dict:
        """A molecule the tier could not label: null labels with `n = 0`, so the loop reads it as unscored."""
        return {
            "schema": er.SCHEMA,
            "name": name,
            "smiles": smiles,
            "method_tier": self.tier.method_tier(),
            "labels": {q: er.summarize([]) for q in QUANTITIES},
            "error": reason,
        }

    def _label(self, name: str, smiles: str) -> dict:
        """The molecule's record: from the cache, else computed now. Never raises on a molecule the tier cannot
        label (that is a failed record); a SMILES that does not parse is the caller's error."""
        canon = _canonical(smiles)
        key = self._key(canon)
        cached = self._load(key)
        if cached is not None:
            return {**{k: v for k, v in cached.items() if k != "_key"}, "name": name}
        cand = Candidate(name=name, smiles=canon)
        try:
            self.tier.run([cand], {})
            rec = er.from_candidate(cand, self.tier, parent_smiles=self.parent_smiles)
        except (ExcitedStateError, ValueError, RuntimeError) as e:
            # A failure is not cached: it may be a transient (memory, a killed worker), and a retry is cheap to ask for.
            return self._failed_record(name, canon, f"{type(e).__name__}: {e}")
        self._store(key, rec)
        return rec

    # ---- one iteration -----------------------------------------------------------------------------------------

    def run(
        self,
        ligand_set: dict[str, str],
        out_dir: str | Path,
        *,
        campaign: str | None = None,
        arm: str | None = None,
        ext: dict | None = None,
    ) -> ScreenOutcome:
        """Label every ligand and write `run-<digest12>.json` and `excited.jsonl` into `out_dir`. The digest is of
        the ligand set and the tier, so running the same iteration again writes the same file; an `out_dir` that
        already holds a run record of another iteration is refused (it is not this screen's to overwrite)."""
        out = Path(out_dir)
        digest = hashlib.sha256(_json_bytes([sorted(ligand_set.items()), self.identity()])).hexdigest()[:12]
        record_path = out / f"run-{digest}.json"
        others = [p for p in out.glob(RECORD_GLOB) if p != record_path] if out.is_dir() else []
        if others:
            raise ExcitedScreenError(f"{out} already holds a different run record ({others[0].name})")
        out.mkdir(parents=True, exist_ok=True)

        started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        records = []
        for name, smiles in ligand_set.items():
            try:
                records.append(self._label(name, smiles))
            except ValueError as e:
                raise ExcitedScreenError(f"{name}: {e}") from None
        failures = {r["name"]: r["error"] for r in records if r.get("error")}
        labelled = [r for r in records if not r.get("error")]
        if not labelled:
            return ScreenOutcome(
                "failed", f"the tier failed on every molecule ({next(iter(failures.values()))})", None, failures
            )

        results: dict = {}
        for q in QUANTITIES:
            block = er.results_block(records, q)
            results[q] = block[q]
            results.setdefault("units", {}).update(block["units"])
        er.write_jsonl(out / RECORDS_FILE, records)
        legacy = {
            "schema": SCHEMA,
            "campaign": campaign,
            "arm": arm,
            "ext": ext or {},
            "ligands": dict(ligand_set),
            **self.identity(),
            "results": results,
            "failures": failures,
            "records": RECORDS_FILE,
            "started_at": started,
            "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        tmp = out / f".{record_path.name}.tmp"
        tmp.write_text(json.dumps(legacy, indent=2, sort_keys=True, default=str))
        tmp.replace(record_path)
        note = f"{len(labelled)} of {len(records)} labelled" + (
            f"; failed: {', '.join(sorted(failures))}" if failures else ""
        )
        return ScreenOutcome("complete", note, record_path, failures)
