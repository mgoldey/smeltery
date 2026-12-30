"""The excited-state screen: what an active-learning iteration runs when the objective is a dye or quencher property.

`smeltery al run` scores each iteration's batch through the pocket funnel (`mcp.screening`), which has no excited-state
stage, so a `lambda_max_nm` objective had nothing to read. `ExcitedScreen` is the other screen: it runs the
`ExcitedStates` tier (vacuum or implicit solvent) on every ligand of the batch, with no target and no poses, and writes
the iteration's run directory in the shape the loop already reads:

    <iter dir>/run-<digest12>.json   the run record: `results` is `excited_record.results_block` for every quantity
                                     the tier produces, `{quantity: {name: {mean, sem, n}}, "units": {...}}`
    <iter dir>/excited.jsonl         one full `smeltery.excited/1` record per ligand (excitations, labels, provenance)

`al.run_loop(..., screener=ExcitedScreen(tier))` takes it in place of the funnel. What it is not:

* It is not a campaign job. It runs in the loop's process, so the job backend's ceiling and `cancel` do not apply to
  it. Its reuse is the stage store (`store`, `smeltery.reuse`): each molecule is one item of the measurement
  (`RunStages.measure_item`), keyed exactly as `smeltery run` keys it (`excited_run.molecule_upstream`, the tier's
  settings, the code identity), so the reference is computed once, an interrupted iteration does not recompute the
  molecules it finished, and a molecule an `[excited_states]` run computed with the same parent and tier is read
  back, not recomputed. The store refuses an unverified or dirty ferric (`why_not`): then nothing is reused.
* It writes its own attestation core record (`excited_core`, `attestation/run.json` beside the run record, through
  attestation-schema's writer; without the `attestation` extra it says so and writes none), so `attest runs` reads
  the iteration and the loop manifest's `core_record_sha256` is its digest.
* Its price is measured, never predicted from structure (a TDDFT or BSE cost depends on the molecule). A molecule's
  process CPU time is recorded when it is computed (`screen.cpu_s`, kept in the stage store). `predicted_cpu_h` is the
  number of molecules not yet labelled times the per-molecule price, which is `cpu_h_per_molecule` when the caller
  states one and otherwise the mean of the CPU time measured so far for this tier; with neither it is `None` and a
  `--budget` refuses to start (it cannot show it is under budget). `price_basis` says which it was.
* A molecule the tier fails on (no conformer embeds, SCF or response does not converge) is recorded with the reason,
  `n = 0` and null labels, and the loop goes on; a batch where every molecule fails ends the iteration `failed`.
"""

from __future__ import annotations

import hashlib
import json
import platform
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import excited_core, excited_run
from . import excited_record as er
from .excited import QUANTITIES, ExcitedStateError, ExcitedStates
from .model import Candidate
from .record import package_identity
from .reuse import RunStages, StageStore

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
    core_record_path: Path | None = None  # attestation/run.json; None without the `attestation` extra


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

    def __init__(
        self,
        tier: ExcitedStates,
        *,
        store: StageStore | None = None,
        parent_smiles: str | None = None,
        cpu_h_per_molecule: float | None = None,
    ):
        if cpu_h_per_molecule is not None and not cpu_h_per_molecule > 0:
            raise ValueError(f"cpu_h_per_molecule must be positive, got {cpu_h_per_molecule!r}")
        self.tier = tier
        self.store = store
        self.parent_smiles = parent_smiles
        self.cpu_h_per_molecule = cpu_h_per_molecule
        self.price_basis = "no per-molecule price is stated and none has been measured yet"
        # the stage store's own rules: nothing reused or stored from an unverified or dirty ferric (smeltery.reuse)
        self._stages = RunStages(None, store)
        self.why_not = self._stages.why_not
        self._memory: dict[str, dict] = {}  # this process's outputs by stage key: a molecule is computed once per loop
        self._cpu_s: list[float] = []  # process CPU seconds of every molecule this screen has computed or loaded
        self._counted: set[str] = set()

    # ---- what the loop asks before it runs ---------------------------------------------------------------------

    def predicted_cpu_h(self, ligand_set: dict[str, str]) -> float | None:
        """CPU-hours for the molecules of `ligand_set` not yet labelled, at the stated or the measured per-molecule
        price; None when there is neither (module docstring). `price_basis` states which, for the budget refusal."""
        if self.cpu_h_per_molecule is not None:
            per_mol, basis = self.cpu_h_per_molecule, f"stated: {self.cpu_h_per_molecule:g} CPU-hours per molecule"
        elif self._cpu_s or self._read_measured():
            per_mol = sum(self._cpu_s) / len(self._cpu_s) / 3600.0
            basis = f"measured: mean CPU time of the {len(self._cpu_s)} molecule(s) of this tier computed so far"
        else:
            self.price_basis = "no per-molecule price is stated (cpu_h_per_molecule) and none has been measured yet"
            return None
        todo = sum(1 for smiles in ligand_set.values() if not self._labelled(smiles))
        self.price_basis = f"{basis}; {todo} of {len(ligand_set)} molecule(s) not yet labelled"
        return todo * per_mol

    def identity(self) -> dict:
        """The screen as the loop manifest and the run record state it: the tier's level of theory and settings."""
        return {"screen": "excited-states", "method_tier": self.tier.method_tier(), "settings": self.tier.settings()}

    # ---- the stage store ---------------------------------------------------------------------------------------

    def _block(self) -> tuple[tuple[str, ...], str | None]:
        """The engines and task `smeltery run` keys this tier's molecules by, read from the tier itself so the two
        callers cannot drift apart (they did: a key missing them would never find a run's entry)."""
        from .reuse import declared_engines, declared_task

        return declared_engines(self.tier), declared_task(self.tier)

    def _key(self, smiles: str) -> str:
        """The molecule's stage key: the same one `smeltery run` gives it (`excited_run.molecule_upstream`)."""
        upstream = excited_run.molecule_upstream(smiles, self.parent_smiles)
        return self._stages.item_key(
            excited_run.SECTION, upstream, excited_run.tier_settings(self.tier), *self._block()
        )

    def _labelled(self, smiles: str) -> bool:
        canon = _canonical(smiles)
        upstream = excited_run.molecule_upstream(canon, self.parent_smiles)
        return self._key(canon) in self._memory or self._stages.has_item(
            excited_run.SECTION, upstream, excited_run.tier_settings(self.tier), *self._block()
        )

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
        """The molecule's record: from this loop's memory or the stage store, else computed now (and stored). Never
        raises on a molecule the tier cannot label (that is a failed record, never stored: it may be a transient
        such as memory or a killed worker); a SMILES that does not parse is the caller's error."""
        canon = _canonical(smiles)
        key = self._key(canon)
        got = self._memory.get(key)
        if got is None:
            cand = Candidate(name=name, smiles=canon)
            try:
                got = self._stages.measure_item(
                    excited_run.SECTION,
                    name,
                    excited_run.molecule_upstream(canon, self.parent_smiles),
                    excited_run.tier_settings(self.tier),
                    lambda: excited_run.molecule_output(self.tier, cand, self.parent_smiles, self._stages),
                    *self._block(),  # the same engines and task `smeltery run` keys this molecule by
                )
            except (ExcitedStateError, ValueError, RuntimeError) as e:
                return self._failed_record(name, canon, f"{type(e).__name__}: {e}")
            self._memory[key] = got
        self._count(key, got.get("cpu_s"))
        # all of this process's threads (ferric's BLAS and rayon workers included) when it was computed
        return {**got["record"], "name": name, "screen": {"cpu_s": got.get("cpu_s")}}

    def _read_measured(self) -> bool:
        """Load the CPU times already measured for THIS tier from the stage store (a resumed loop prices its first
        iteration before it reads any molecule back). Only molecules of this tier's level of theory count. True
        when any was found."""
        if self.store is None or not self._stages.enabled:
            return False
        tier = self.tier.method_tier()
        for e in self.store.entries(excited_run.SECTION):
            if (e.output.get("record") or {}).get("method_tier") == tier:
                self._count(e.key, e.output.get("cpu_s"))
        return bool(self._cpu_s)

    def _count(self, key: str, cpu_s) -> None:
        """Keep a molecule's measured CPU time for the price (once per molecule, however often it is read back)."""
        if key not in self._counted and isinstance(cpu_s, int | float) and cpu_s >= 0:
            self._counted.add(key)
            self._cpu_s.append(float(cpu_s))

    # ---- one iteration -----------------------------------------------------------------------------------------

    def run(
        self,
        ligand_set: dict[str, str],
        out_dir: str | Path,
        *,
        campaign: str | None = None,
        arm: str | None = None,
        ext: dict | None = None,
        arm_quantity: str | None = None,
        arm_direction: str | None = None,
    ) -> ScreenOutcome:
        """Label every ligand and write `run-<digest12>.json` and `excited.jsonl` into `out_dir`. The digest is of
        the ligand set and the tier, so running the same iteration again writes the same file; an `out_dir` that
        already holds a run record of another iteration is refused (it is not this screen's to overwrite).

        `arm_quantity` / `arm_direction` ("min" or "max"): what an arm of the family is compared on, for the core
        record's `best_<quantity>` / `mean_<quantity>` (`excited_core`); absent, a named arm gets none."""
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
            "smeltery": package_identity("smeltery"),
            "smeltery_version": package_identity("smeltery").get("version"),
            "ferric": package_identity("ferric"),
            "host": {"python": platform.python_version(), "platform": platform.platform()},
            "started_at": started,
            "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        tmp = out / f".{record_path.name}.tmp"
        tmp.write_text(json.dumps(legacy, indent=2, sort_keys=True, default=str), encoding="utf-8")
        tmp.replace(record_path)
        note = f"{len(labelled)} of {len(records)} labelled" + (
            f"; failed: {', '.join(sorted(failures))}" if failures else ""
        )
        core = excited_core.emit_core_record(
            record_path, list(QUANTITIES), arm_quantity=arm_quantity, arm_direction=arm_direction
        )
        return ScreenOutcome("complete", note, record_path, failures, core)
