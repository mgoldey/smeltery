"""The `[structure]` stage without the docking extra: config rules, structure selection, centres, network opt-in.

What needs Meeko / Vina / pdb2pqr30 (the prepared receptor, the frame checks against a real PDBQT) is in
tests/test_docking_structure_cli.py. Every test here must be able to fail: the selection and centre tests assert
numbers computed independently of the code under test.
"""

from __future__ import annotations

import copy
import json
import pathlib
import tomllib

import pytest

from smeltery.cli import ConfigError, StageError, build_plan, validate_config
from smeltery.prep import PrepConfigError, PrepError, clean_receptor, obtain_structure, reference_ligand_centroid
from smeltery.record import RunRecord

DATA = pathlib.Path(__file__).parent / "data"

STRUCT = """
campaign = "s"
parent = "ethanol"

[structure]
spec = "pocket_pep5.pdb"
center = [0.4, -0.1, -0.1]
pocket_cutoff = 12.0

[candidates]
ethanol = "CCO"
propanol = "CCCO"

[docking]
box_size = [22.0, 16.0, 16.0]

[cut]
keep = 1
floor = 0.0
"""


def cfg_of(text=STRUCT):
    return tomllib.loads(text)


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda c: c["structure"].pop("pocket_cutoff"), "no default cutoff"),
        (lambda c: c["structure"].update(pocket_cutoff=0), "no default cutoff"),
        (lambda c: c["structure"].update(pocket_cutoff="12"), "no default cutoff"),
        (lambda c: c["structure"].pop("center"), "exactly one of"),
        (lambda c: c["structure"].update(reference_ligand="LIG"), "exactly one of"),
        (lambda c: c["structure"].update(center=[1, 2]), "three numbers"),
        (lambda c: c["structure"].pop("spec"), "spec is required"),
        (lambda c: c["structure"].update(provider="esmfold"), "provider must be"),
        (lambda c: c["structure"].update(allow_network="yes"), "allow_network"),
        (lambda c: c["structure"].update(chains=[]), "chains"),
        (lambda c: c["structure"].update(typo=1), "unknown key"),
        (lambda c: c.update(pocket={"file": "x.pdb"}), r"\[pocket\] cannot be combined"),
        (lambda c: c["docking"].update(receptor="r.pdbqt"), "come from"),
        (lambda c: c["docking"].update(box_center=[0, 0, 0]), "come from"),
        (lambda c: c.update(poses={"n_poses": 4}), "no effect when the parent is docked"),
        (
            lambda c: (c["structure"].pop("center"), c["structure"].update(provider="afdb", reference_ligand="LIG")),
            "experimental structure",
        ),
    ],
)
def test_a_bad_structure_section_is_a_config_error(mutate, message):
    cfg = cfg_of()
    mutate(cfg)
    with pytest.raises(ConfigError, match=message):
        validate_config(cfg)


def test_the_structure_section_is_valid_as_written_and_without_a_docking_table():
    validate_config(cfg_of())
    no_docking = cfg_of()
    del no_docking["docking"]
    validate_config(no_docking)


def test_the_structure_example_config_is_valid():
    validate_config(tomllib.loads((pathlib.Path(__file__).parents[1] / "examples" / "mwe_structure.toml").read_text()))


def test_a_structure_stage_needs_an_output_directory():
    with pytest.raises(ConfigError, match="output directory"):
        build_plan(validate_config(cfg_of()))


PDB = "\n".join(
    [
        "ATOM      1  N   GLY A   1       0.000   0.000   0.000  1.00  0.00           N  ",
        "ATOM      2  CA AGLY A   1       1.000   0.000   0.000  1.00  0.00           C  ",
        "ATOM      3  CA BGLY A   1       9.000   9.000   9.000  1.00  0.00           C  ",
        "ATOM      4  N   ALA B   1      20.000   0.000   0.000  1.00  0.00           N  ",
        "HETATM    5  O   HOH A 101       3.000   3.000   3.000  1.00  0.00           O  ",
        "HETATM    6  C1  LIG A 201       4.000   0.000   0.000  1.00  0.00           C  ",
        "HETATM    7  C2  LIG A 201       6.000   0.000   0.000  1.00  0.00           C  ",
        "HETATM    8  H1  LIG A 201      50.000  50.000  50.000  1.00  0.00           H  ",
        "ENDMDL",
        "ATOM      9  N   GLY A   1     -99.000 -99.000 -99.000  1.00  0.00           N  ",
        "",
    ]
)


def test_clean_receptor_keeps_first_model_protein_altloc_a_and_counts_what_it_drops():
    text, info = clean_receptor(PDB, None)
    kept = [line for line in text.splitlines() if line.startswith("ATOM")]
    assert len(kept) == 3  # N, CA (altloc A), N of chain B; not altloc B, not the second model
    assert all(line[16] == " " for line in kept)  # altloc column blanked
    assert "-99.000" not in text and "9.000   9.000" not in text
    assert info["hetatm_dropped"] == {"HOH": 1, "LIG": 3}
    assert info["n_altloc_dropped"] == 1 and info["n_protein_atoms"] == 3
    only_a, info_a = clean_receptor(PDB, ["A"])
    assert only_a.count("ATOM") == 2 and info_a["chains"] == ["A"]


def test_clean_receptor_refuses_a_structure_with_no_protein():
    with pytest.raises(PrepError, match="no protein ATOM"):
        clean_receptor(PDB, ["Z"])


def test_reference_ligand_centroid_is_the_heavy_atom_mean():
    xyz, info = reference_ligand_centroid(PDB, "LIG")
    assert xyz == (5.0, 0.0, 0.0)  # (4+6)/2; the hydrogen at 50,50,50 is ignored
    assert info == {"residue": "LIG:A:201", "n_heavy_atoms": 2}
    assert reference_ligand_centroid(PDB, "LIG:A:201")[0] == xyz


def test_reference_ligand_must_exist_and_be_unambiguous():
    with pytest.raises(PrepConfigError, match="no such HETATM"):
        reference_ligand_centroid(PDB, "XYZ")
    with pytest.raises(PrepConfigError, match="no such HETATM"):
        reference_ligand_centroid(PDB, "HOH")  # water is never a ligand
    two = PDB.replace(
        "ENDMDL", "HETATM   99  C1  LIG B 202      30.000   0.000   0.000  1.00  0.00           C  \nENDMDL"
    )
    with pytest.raises(PrepConfigError, match="several residues"):
        reference_ligand_centroid(two, "LIG")
    assert reference_ligand_centroid(two, "LIG:B")[0] == (30.0, 0.0, 0.0)


def test_a_pdb_id_needs_the_network_opt_in_and_a_local_file_does_not(tmp_path):
    def boom(url):
        raise AssertionError("the network must not be touched")

    with pytest.raises(PrepConfigError, match="allow_network"):
        obtain_structure("1abc", "pdb", tmp_path, False, boom)
    with pytest.raises(PrepConfigError, match="allow_network"):
        obtain_structure("P69905", "afdb", tmp_path, False, boom)
    res = obtain_structure(str(DATA / "pocket_pep5.pdb"), "pdb", tmp_path, False, boom)
    assert res.kind == "EXPERIMENTAL"
    with pytest.raises(PrepConfigError, match="not an existing"):
        obtain_structure("nope.pdb", "pdb", tmp_path, True, boom)


def test_a_fetched_pdb_id_is_experimental_and_names_its_url(tmp_path):
    seen = []

    def fetch(url):
        seen.append(url)
        return (DATA / "pocket_pep5.pdb").read_bytes()

    res = obtain_structure("1ABC", "pdb", tmp_path, True, fetch)
    assert res.kind == "EXPERIMENTAL" and seen == ["https://files.rcsb.org/download/1ABC.pdb"]
    assert res.source == seen[0]


def test_a_prediction_keeps_its_label_licence_and_attribution(tmp_path):
    tiny = (DATA / "afdb_tiny.pdb").read_bytes()

    def fetch(url):
        if "api/prediction" in url:
            return json.dumps(
                [{"pdbUrl": "https://example.invalid/m.pdb", "latestVersion": 4, "entryId": "AF-X-F1"}]
            ).encode()
        return tiny

    res = obtain_structure("P69905", "afdb", tmp_path, True, fetch)
    d = res.to_dict()
    assert res.kind == "PREDICTED" and d["license_id"] == "CC-BY-4.0" and "CC BY 4.0" in d["attribution"]


def test_a_provider_that_cannot_answer_is_a_stage_error_with_its_reason(tmp_path):
    def fetch(url):
        raise OSError("offline")

    with pytest.raises(PrepError, match="could not fetch"):
        obtain_structure("1ABC", "pdb", tmp_path, True, fetch)


GATED = """
campaign = "g"
parent = "ethanol"

[candidates]
ethanol = "CCO"
propanol = "CCCO"

[poses]
n_poses = 2
relax_unmapped = true

[[pocket.site]]
q = 1.0
atom = 2
from_atom = 1
distance = 3.0

[gates]
forcefield = true
max_strain_kcal = 1.0e6

[cut]
keep = 1
floor = 0.0
"""


def _digest(cfg):
    plan = build_plan(cfg)
    return RunRecord(cfg["campaign"], plan.inputs, plan.tiers, {}).input_digest


def test_the_strain_gate_rejects_loudly_and_is_in_the_digest():
    ok = cfg_of(GATED)
    plan = build_plan(validate_config(copy.deepcopy(ok)))
    assert plan.stage_log[-1]["kind"] == "gate" and plan.inputs["gates"]["max_strain_kcal"] == 1.0e6
    tight = copy.deepcopy(ok)
    tight["gates"]["max_strain_kcal"] = 1e-9  # strain is E_mmff - E_mmff_relaxed >= 0 and not exactly 0
    looser = copy.deepcopy(ok)
    looser["gates"]["max_strain_kcal"] = 2.0e6
    assert _digest(looser) != _digest(ok)  # the threshold is a knob: it is in the digest
    with pytest.raises(StageError, match="max_strain_kcal"):
        build_plan(validate_config(tight))
    none = copy.deepcopy(ok)
    del none["gates"]["max_strain_kcal"]
    plan_none = build_plan(validate_config(none))
    assert plan_none.stage_log[-1]["kind"] == "recorded"  # no threshold: recorded, and honest about it
    assert "max_strain_kcal" not in plan_none.inputs["gates"]  # configs from before the knob keep their digests
    assert _digest(none) != _digest(ok)


def test_the_strain_threshold_needs_the_forcefield_gate():
    cfg = cfg_of(GATED)
    cfg["gates"]["forcefield"] = False
    with pytest.raises(ConfigError, match="needs forcefield = true"):
        validate_config(cfg)
    cfg["gates"].update(forcefield=True, max_strain_kcal=-1)
    with pytest.raises(ConfigError, match="positive number"):
        validate_config(cfg)


def test_the_funnel_counts_every_stage_and_marks_the_cut_unranked():
    from smeltery.cli import funnel_counts
    from smeltery.funnel import CutResult

    plan = build_plan(validate_config(cfg_of(GATED)))
    plan_rows = funnel_counts(plan)
    assert [r["stage"] for r in plan_rows] == ["poses", "pocket", "parity", "field_clash", "forcefield"]
    assert all(r["candidates_in"] == 2 == r["candidates_out"] for r in plan_rows)
    ranked = funnel_counts(plan, CutResult([["a"], ["b"]], ["a"], False, 2.0, 0.0))[-2:]
    assert ranked[0] == {
        "stage": "field_interaction",
        "kind": "measure",
        "candidates_in": 2,
        "candidates_out": 2,
        "seconds": None,  # no measurement ran: its wall time is unknown, never 0
    }
    assert ranked[1]["stage"] == "cut" and ranked[1]["candidates_in"] == 1 and ranked[1]["candidates_out"] == 1
    unranked = funnel_counts(plan, CutResult([["a", "b"]], None, True, 2.0, 0.0, ["x"]))[-1]
    assert unranked["candidates_out"] is None and unranked["unranked"] is True


def test_the_funnel_carries_the_seconds_of_every_stage_including_one_that_logs_nothing():
    """Every funnel row carries the wall time of its own stage, not just the measurement's.

    The per-stage comprehension used to copy four keys and drop the time, so `GET /api/runs/{id}/stages` reported
    `seconds: null` for every row but the measurement although the run had timed them all. Electron parity is the
    awkward one: it writes no stage-log entry, so `funnel_counts` synthesises its row and its seconds have to be
    read from the plan's own tally rather than copied from an entry beside it.
    """
    from smeltery.cli import funnel_counts

    plan = build_plan(validate_config(cfg_of(GATED)))
    rows = {r["stage"]: r for r in funnel_counts(plan)}
    assert set(rows) == {"poses", "pocket", "parity", "field_clash", "forcefield"}
    for name, row in rows.items():
        assert isinstance(row["seconds"], float) and row["seconds"] > 0.0, name
    assert "parity" not in {e["stage"] for e in plan.stage_log}
    assert rows["parity"]["seconds"] == plan.stage_seconds["parity"]
    assert rows["poses"]["seconds"] == plan.stage_log[0]["seconds"]


def test_a_fetched_structure_is_staged_beside_the_run_and_read_back_with_no_network(tmp_path):
    """The difference between a record that says what ran and one that can run again.

    `stage_inputs` can only stage what is already a file, so a PDB id is left alone: at staging time there is
    nothing on disk. The bytes arrive when the structure stage fetches them, and the only thing kept until now was
    the cleaned receptor, which is not the same file -- re-running from it would skip the chain selection and the
    cleaning that made it.
    """
    calls = []

    def fetch(url):
        calls.append(url)
        return (DATA / "pocket_pep5.pdb").read_bytes()

    first = obtain_structure("1ABC", "pdb", tmp_path, True, fetch, tmp_path)
    assert len(calls) == 1 and first.kind == "EXPERIMENTAL"
    staged = next(tmp_path.glob("inputs/*/1ABC.pdb"))
    assert staged.read_text() == (DATA / "pocket_pep5.pdb").read_text()

    # The same run directory, no network allowed and a fetch that would fail the test if it ran.
    def boom(url):  # pragma: no cover - called only if the staged copy was ignored
        raise AssertionError(f"fetched {url} when a staged copy was beside the run")

    again = obtain_structure("1ABC", "pdb", tmp_path, False, boom, tmp_path)
    assert len(calls) == 1, "the second call must not have fetched"
    assert again.text == first.text
    # The source stays the spec, not the path of the copy: what both runs used is that structure, and two runs of
    # the same structure must read as the same input.
    # The source is the one the first run recorded, the URL it was fetched from, not the path of the copy: two
    # runs of the same structure must read as the same input.
    assert again.source == first.source and again.fetch_record().get("staged") == "1ABC.pdb"

    # The whole point: the re-run must hash to the same inputs as the run it reproduces. `fetch_info` is kept out
    # of `to_dict()` for exactly this reason, so noting the copy must not leak into the digest.
    assert again.to_dict() == first.to_dict()


def test_without_an_out_dir_a_fetch_is_not_staged_and_nothing_is_read_back(tmp_path):
    """Staging is a property of running into a directory. `pocket_preview` asks for a structure with no run
    directory at all, and must keep fetching rather than quietly reading some other run's copy."""
    calls = []

    def fetch(url):
        calls.append(url)
        return (DATA / "pocket_pep5.pdb").read_bytes()

    obtain_structure("1ABC", "pdb", tmp_path, True, fetch, tmp_path)
    assert list(tmp_path.glob("inputs/*/1ABC.pdb"))

    # No out_dir: the copy beside tmp_path is not consulted, and the network opt-in is still required.
    with pytest.raises(PrepConfigError, match="set allow_network"):
        obtain_structure("1ABC", "pdb", tmp_path, False, fetch)
    assert len(calls) == 1


def test_a_staged_copy_whose_bytes_changed_is_not_served(tmp_path):
    """A hash directory whose contents no longer hash to it is not what the run used, and serving it would be
    worse than fetching afresh: the run would silently continue from bytes nobody recorded."""

    def fetch(url):
        return (DATA / "pocket_pep5.pdb").read_bytes()

    obtain_structure("1ABC", "pdb", tmp_path, True, fetch, tmp_path)
    next(tmp_path.glob("inputs/*/1ABC.pdb")).write_text("ATOM      1  N   ALA A   1       0.0   0.0   0.0\n")

    with pytest.raises(PrepConfigError, match="set allow_network"):
        obtain_structure("1ABC", "pdb", tmp_path, False, fetch, tmp_path)
