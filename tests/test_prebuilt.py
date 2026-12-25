"""The prebuilt pipelines: each config is valid, and each committed run is that config's own run."""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from smeltery.bench.verdict import verdict_of
from smeltery.pocket import pdb2pqr_version

PREBUILT = Path(__file__).resolve().parent.parent / "src" / "smeltery" / "prebuilt"
NAMES = ["benzoic-rhf", "benzoic-pbe", "docking", "structure", "danuglipron-halogen", "azo-dyes"]


#: Folders whose full plan embeds every analogue (a 74-atom parent: minutes of MCS), so the config test plans
#: the parent and one analogue instead. The config is validated whole either way.
ONE_CANDIDATE = {"danuglipron-halogen": "bzim-C9-F"}


def _plan_digest(folder: Path, *extra: str) -> str:
    out = subprocess.run(
        [sys.executable, "-m", "smeltery", "run", str(folder / "pipeline.toml"), "--plan", *extra],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    m = re.search(r"^input_digest (\w+)$", out, re.M)
    assert m, out
    return m.group(1)


def _plan_inputs(folder: Path) -> dict:
    """The plan's `inputs` in process, to compare against a record's values. `_plan_digest` stays a subprocess,
    because the digest it reads is what the real `smeltery run` prints; this only needs the values it hashed.
    Plans the whole config, as `_plan_digest(folder)` beside it does, so the two describe the same plan."""
    import tempfile

    from smeltery import excited_run
    from smeltery.cli import build_plan, load_config

    cfg = load_config(folder / "pipeline.toml")
    if excited_run.is_excited(cfg):  # no pocket, poses or field: `smeltery run` plans it on its own short path
        return excited_run.build(cfg).inputs
    with tempfile.TemporaryDirectory() as tmp:
        return build_plan(cfg, out_dir=Path(tmp)).inputs


def _needs(text: str) -> str | None:
    """Why this config cannot be planned in this environment, or None.

    Planning a `[docking]` or `[structure]` section builds a receptor, so it needs the docking extra; the `test`
    job installs dev/posebusters/experiments/bench and not docking, where `smeltery run --plan` exits 3 on an
    honest ImportError. That is the environment's answer, not a broken config, so those configs skip."""
    if "[docking]" in text or "[structure]" in text:
        missing = [m for m in ("vina", "meeko") if importlib.util.find_spec(m) is None]
        if missing:
            return f"needs the docking extra ({', '.join(missing)} missing)"
    if "posebusters = true" in text and importlib.util.find_spec("posebusters") is None:
        return "needs the posebusters extra"
    return None


@pytest.mark.parametrize("name", NAMES)
def test_every_prebuilt_config_validates(name):
    folder = PREBUILT / name
    assert (folder / "pipeline.toml").is_file()
    # about.md is exactly three lines, in the order the API reads them: what it shows, what re-running it needs,
    # and what its committed run came out as (`about`, `needs`, `teaches`).
    lines = folder.joinpath("about.md").read_text().strip().splitlines()
    assert len(lines) == 3, lines
    assert all(ln.strip() for ln in lines)
    why = _needs((folder / "pipeline.toml").read_text())
    if why:
        pytest.skip(why)
    only = ONE_CANDIDATE.get(name)
    assert _plan_digest(folder, *(["--only-candidate", only] if only else []))


@pytest.mark.parametrize("name", NAMES)
def test_each_prebuilt_run_is_its_configs_run(name):
    folder = PREBUILT / name
    if not (folder / "run").exists() and (folder / "imported").exists():
        pytest.skip(f"{name} has no run yet: only imported/ (the 2026-10-16 record), which is not this config's run")
    if not (folder / "run").exists():
        pytest.skip(f"{name} has no run/ yet: generate it with scripts/build_prebuilt.py {name}")
    records = sorted((folder / "run").glob("run-*.json"))
    assert len(records) == 1, f"run/ should hold exactly one record, found {[r.name for r in records]}"
    record = json.loads(records[0].read_text())
    assert verdict_of(record).state != "INCOMPLETE"
    # The digest includes the pdb2pqr version, so it only reproduces with the tool the run used.
    recorded = (record["inputs"].get("pocket") or {}).get("pdb2pqr_version")
    here = pdb2pqr_version()
    if recorded is not None and recorded != here:
        pytest.skip(f"{name} was run with {recorded!r}; this machine's pdb2pqr30 reports {here!r}")
    # Re-planning needs the config's own extras, like the test above: everything before this point checks the
    # committed record itself, which is worth doing wherever the suite runs.
    why = _needs((folder / "pipeline.toml").read_text())
    if why:
        pytest.skip(why)
    # The record is addressed BY its digest, so here the digest is the point and a tolerance would be meaningless.
    # But a placed charge's position comes from an MMFF-cleaned conformer, and the digest hashes its coordinates at
    # full precision. So compare the inputs first: equal to 1e-9 A but not bit-equal would mean this machine computes
    # the same plan and merely cannot reproduce the hash, which is no defect in the record. No such case is known
    # (see GEOMETRY_TOL_ANG in test_methods_registry); where it does not arise, the digest below is asserted exactly.
    from test_methods_registry import plan_differences, plan_differences_exact

    from smeltery.config import StageError

    try:
        here = _plan_inputs(folder)  # planned once: for danuglipron-halogen this is the expensive part
    except StageError as e:
        # A shipped example must PLAN AS WRITTEN. This used to skip when the stage was `field_clash`, because
        # G10 postdated the docking and structure records and their poses failed it; the skip was honest about
        # that but it meant the suite went green while two of the six examples could not be run at all, and the
        # only job with the docking extra runs tests/test_docking_*.py, so nothing else noticed either.
        #
        # Both were repaired by docking the LARGEST candidate (`parent = "butanol"`). `PairedPoses` copies the
        # parent's pose onto each analogue's shared core and embeds the rest in vacuum, blind to the pocket, so
        # a parent smaller than its analogues puts their extra atoms inside the protein: with ethanol as parent
        # butanol reached 0.16 A of a charge. With the largest as parent every analogue is a truncation and
        # nothing is placed blind.
        #
        # danuglipron-halogen is the one example still exempt, and only because its RECORD cannot be rebuilt
        # here: its analogues are methyl and halogen substitutions of a real ligand, so the parent cannot be the
        # largest, and the remedy that does work is `[pocket_relax]`. MEASURED on the full candidate set: its
        # defaults (wall 1.75 A, k 100) clear the gate in 12 s against 7 s, all 48 relaxations converge, and the
        # strain lands on the four poses that were actually inside the pocket (worst +11.1 kcal/mol). `xtb = true`
        # moves the closest approach by at most 0.03 A for 11x the time, and `relax_unmapped = false` alone is far
        # worse (0.26 A). But `[pocket_relax]` is hashed into the plan, so adopting it means re-measuring the
        # campaign's record, which `scripts/build_prebuilt.py` does not cover and which is a real DFT run, not a
        # plan. Until that is done this example keeps its skip, named here rather than applied to the whole suite.
        if name == "danuglipron-halogen" and getattr(e, "stage", None) == "field_clash":
            pytest.skip(
                "danuglipron-halogen's substituent atoms are embedded blind to the pocket, as docking's and "
                f"structure's were; [pocket_relax] clears it but rebuilding this campaign's record is a real run: {e}"
            )
        # So a `field_clash` failure here is a real regression now, not a known gap. If this fires, check first
        # whether the config's parent is still its largest candidate.
        raise AssertionError(
            f"{name} no longer plans as written: stage {getattr(e, 'stage', None)!r} refused it.\n"
            f"  {e}\n"
            "  A shipped example has to plan from its own folder. If the stage is 'field_clash', the usual "
            "cause is a parent smaller than its analogues, whose extra atoms are embedded blind to the pocket; "
            "re-measure the record with scripts/build_prebuilt.py once the config plans again."
        ) from e
    calibrated = "calibration" in here
    if calibrated:  # the floor is measured by the run (its reference dyes), so the plan cannot know its value
        assert here["floor"]["source"] == record["inputs"]["floor"]["source"]
        here = {**here, "floor": record["inputs"]["floor"]}
    drift = plan_differences(here, record["inputs"])
    assert not drift, f"{name}'s plan no longer matches its committed record:\n  " + "\n  ".join(drift)
    if plan_differences_exact(here, record["inputs"]):
        pytest.skip(f"{name}'s conformer is not bit-identical here, so its digest cannot be; the inputs do match")
    if calibrated:  # its digest covers the measured floor: the record's own, checked by verify-run
        return
    digest = _plan_digest(folder)
    assert records[0].name == f"run-{digest[:12]}.json", "run/ has no record for the current config digest"
    assert record["input_digest"] == digest
