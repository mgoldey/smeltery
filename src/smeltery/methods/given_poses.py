"""`given_poses`: every candidate keeps its OWN geometry; poses are paired by one shared rigid motion.

`[poses]` (`PairedPoses`) pairs an analogue to the parent by COPYING the maximum common substructure's
coordinates from parent pose i. That makes the self-pair exactly 0 by construction and cancels pose noise, but it
needs a common core, so it cannot pair a **topology change** -- an analogue that deletes or inserts a linker atom.
Forced onto the parent's core such an analogue is placed one bond out and clashes with the receptor, which the
PoseBusters gate correctly refuses (measured on PLB cdk8 `lig_28`, which deletes an amide carbonyl: 2.93 A from the
receptor in its own crystal pose, clashing in 5 of 6 core-copied poses).

This method is the other pairing scheme, the one the PLB studies used (`docs/benchmarks/plb_plan.md` section 3.2,
`scripts/run_plb_ddE.py`): **pose 0 is each ligand's own conformer as given; pose k applies ONE rigid motion -- the
same rotation and translation, about one shared pivot -- to every ligand.** "Paired" then means pose k of every
ligand is that ligand's own geometry moved by the same displacement, so what parent and analogue share (the field
and the displacement) still cancels in the difference, without any atom being copied between molecules.

The two schemes measure different quantities and must never be compared:

| | `[poses]` (`PairedPoses`) | `[given_poses]` (this) |
|---|---|---|
| analogue core | copied from the parent's pose | its own, as given |
| needs a common core | yes (refuses a topology change) | no |
| self-pair ddE | exactly 0 BY CONSTRUCTION | 0 because both legs are the same numbers |
| pose 0 | parent's docked/ETKDG/bound conformer | each ligand's own conformer |

`settings()` therefore reports `pairing = "shared_rigid_motion"`, which enters the run digest, so a run under one
scheme can never collide with a run under the other.

The geometry comes from an SDF with one 3-D record per candidate, matched by record name (`_Name`) to the
candidate's name in `[candidates]`. Each record must already be in the atom order of
`AddHs(MolFromSmiles(candidate's SMILES))` -- the order `smeltery` uses everywhere -- and that is checked, not
assumed: a permuted record would pair the wrong atoms. `scaffold_maps` stays empty, because no core is copied.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
from rdkit import Chem

from .. import sdf_io
from ..config import ConfigError, _validate_section
from ..model import Candidate, Pose
from ..tiers import PairedPoses, _mol_with_h
from . import MethodSpec, register, registry
from .catalog import Param

#: Pivots `[given_poses] pivot` accepts.
PIVOTS = ("parent_centroid", "all_centroid")


@dataclass(frozen=True)
class GivenPosesKnobs:
    """The `[given_poses]` knobs. `file` and `seed` have no default: a run states which conformers and which motion."""

    file: str
    seed: int
    n_poses: int = 6
    jitter_deg: float = 15.0
    jitter_ang: float = 0.5
    pivot: str = "parent_centroid"


def shared_transform(seed: int, k: int, max_deg: float, max_shift: float) -> tuple[np.ndarray, np.ndarray]:
    """(R, t) of pose k >= 1, drawn from `default_rng([seed, k])`.

    Byte-for-byte the draw `scripts/run_plb_ddE.py` made for the committed cdk2 and tyk2 results, so a pipeline run
    of those series reproduces them: axis ~ normal(3) normalised, angle ~ uniform(-max_deg, max_deg), shift ~
    uniform(-max_shift, max_shift) per axis, in that order from one rng stream.
    """
    rng = np.random.default_rng([seed, k])
    axis = rng.normal(size=3)
    axis /= np.linalg.norm(axis)
    theta = np.deg2rad(rng.uniform(-max_deg, max_deg))
    kx = np.array([[0, -axis[2], axis[1]], [axis[2], 0, -axis[0]], [-axis[1], axis[0], 0]])
    rot = np.eye(3) + np.sin(theta) * kx + (1 - np.cos(theta)) * (kx @ kx)
    return rot, rng.uniform(-max_shift, max_shift, size=3)


def poses_from_sdf(path: Path, smiles_by_name: dict[str, str]) -> dict[str, Pose]:
    """One `Pose` per candidate, read from `path` by record name, in `AddHs(MolFromSmiles(...))` atom order.

    Refuses a candidate with no record, a record whose element sequence is not the SMILES-with-hydrogens order
    (a permuted record would pair the wrong atoms), and a record with no conformer.
    """
    records: dict[str, Chem.Mol] = {}
    for mol in sdf_io.read_sdf(path):
        if mol is None:
            continue
        name = mol.GetProp("_Name") if mol.HasProp("_Name") else ""
        if name and name not in records:
            records[name] = mol
    out: dict[str, Pose] = {}
    for name, smiles in smiles_by_name.items():
        mol = records.get(name)
        if mol is None:
            raise ValueError(
                f"{path.name}: no record named {name!r} (found {sorted(records)[:8]}); "
                "every candidate needs its own 3-D record"
            )
        if mol.GetNumConformers() == 0:
            raise ValueError(f"{path.name}: record {name!r} has no 3-D conformer")
        want = _mol_with_h(smiles)
        want_symbols = tuple(a.GetSymbol() for a in want.GetAtoms())
        got_symbols = tuple(a.GetSymbol() for a in mol.GetAtoms())
        if got_symbols != want_symbols:
            raise ValueError(
                f"{path.name}: record {name!r} atom order is not that of the SMILES with hydrogens added "
                f"({len(got_symbols)} atoms vs {len(want_symbols)}); "
                "write the record from AddHs(MolFromSmiles(smiles)) so mapped atoms agree"
            )
        out[name] = Pose(want_symbols, np.array(mol.GetConformer().GetPositions(), dtype=float))
    return out


class SharedMotionPoses(PairedPoses):
    """Pose ensembles built by one shared rigid motion of each candidate's own conformer.

    Subclasses `PairedPoses` so the plan, the record and the digest keep one pose-stage interface (`settings`,
    `produces`, `estimate_cost`, `scaffold_maps`); `run` replaces the core copy entirely. No MCS is searched, no
    atom is copied between molecules, and `scaffold_maps` stays empty.
    """

    #: The tier name, overriding `PairedPoses.name`. It must be a CLASS attribute, not set in
    #: `__init__`: `smeltery.tier_registry` reads the name off the class (and `tests/
    #: test_tier_registry.py` scans the source for it), so an instance-only name would both
    #: collide with `paired_poses` in the registry and hide this tier from the source scan.
    name = "given_poses"
    #: The geometry is read from an SDF, not searched; RDKit parses it and applies the shared rigid motion.
    engines = ("rdkit",)
    task = "prepare"

    def __init__(self, given: dict[str, Pose], pivot: str = "parent_centroid", **kw):
        super().__init__(**kw)
        # `PairedPoses` is a dataclass, so its generated __init__ has just assigned the FIELD default
        # ("paired_poses") onto this instance, shadowing the class attribute above. Restore it here, so
        # the instance, the class and the registry all agree.
        self.name = type(self).name
        if pivot not in PIVOTS:
            raise ValueError(f"pivot must be one of {PIVOTS}, got {pivot!r}")
        self.given = given
        self.pivot = pivot

    def settings(self) -> dict:
        """The knobs that define the quantity. `pairing` names the scheme, so a shared-motion run can never share a
        digest with a core-copied one; the core-copy-only knobs are left out because no core is searched."""
        return {
            "pairing": "shared_rigid_motion",
            "n_poses": self.n_poses,
            "seed": self.seed,
            "jitter_deg": self.jitter_deg,
            "jitter_ang": self.jitter_ang,
            "pivot": self.pivot,
        }

    def _pivot_point(self, candidates: list[Candidate], parent: Candidate) -> np.ndarray:
        if self.pivot == "parent_centroid":
            return self.given[parent.name].coords_ang.mean(axis=0)
        stacked = np.vstack([self.given[c.name].coords_ang for c in candidates])
        return stacked.mean(axis=0)

    def run(self, candidates: list[Candidate], ctx: dict) -> None:
        parent = ctx["parent"]
        missing = [c.name for c in candidates if c.name not in self.given]
        if missing:
            raise ValueError(f"no given pose for {missing}")
        self.scaffold_maps = {}
        self.unvalidated_cores = set()
        pivot = self._pivot_point(candidates, parent)
        motions = [shared_transform(self.seed, k, self.jitter_deg, self.jitter_ang) for k in range(1, self.n_poses)]
        for cand in candidates:
            base = self.given[cand.name]
            poses = [Pose(base.symbols, base.coords_ang.copy())]
            for rot, shift in motions:
                moved = (base.coords_ang - pivot) @ rot.T + pivot + shift
                poses.append(Pose(base.symbols, moved))
            cand.poses = poses


def _resolve(cfg: dict, name: str) -> Path:
    """A path from the config: absolute as given, otherwise relative to the config file's directory."""
    p = Path(name)
    return p if p.is_absolute() else Path(cfg.get("_dir", ".")) / p


class GivenPoses:
    """The `candidate_poses` hook: `[given_poses]` builds every candidate's poses, so no pairing stage follows."""

    def candidate_poses(
        self, cfg: dict, candidates: list[Candidate], parent: Candidate, ctx: dict
    ) -> SharedMotionPoses:
        k = GivenPosesKnobs(**cfg["given_poses"])
        path = _resolve(cfg, k.file)
        if not path.is_file():
            raise FileNotFoundError(f"[given_poses] file {k.file!r}: no such file ({path})")
        given = poses_from_sdf(path, {c.name: c.smiles for c in candidates})
        return SharedMotionPoses(
            given,
            pivot=k.pivot,
            n_poses=k.n_poses,
            seed=k.seed,
            jitter_deg=k.jitter_deg,
            jitter_ang=k.jitter_ang,
        )


def _validate(cfg: dict) -> None:
    """`[given_poses]`: a table of its knobs with `file` and `seed` set, beside no other pose source and no
    `[poses]` core-copy knobs (they play no part here, so silently ignoring them would mislead)."""
    if "given_poses" not in cfg:
        return
    _validate_section(registry()["given_poses"], cfg)
    s = cfg["given_poses"]
    for other in ("docking", "structure", "bound_pose"):
        if other in cfg and other != "structure":
            raise ConfigError(f"[given_poses] gives every candidate's poses; [{other}] gives the parent's: keep one")
    for key in ("file", "seed"):
        if key not in s:
            raise ConfigError(f"[given_poses] needs {key!r}")
    if not isinstance(s["file"], str) or not s["file"]:
        raise ConfigError("[given_poses] file must be a path (a string)")
    if s.get("pivot", "parent_centroid") not in PIVOTS:
        raise ConfigError(f"[given_poses] pivot must be one of {PIVOTS}, got {s.get('pivot')!r}")

    def whole(key: str, low: int) -> None:
        v = s.get(key, low)
        if not isinstance(v, int) or isinstance(v, bool) or v < low:
            raise ConfigError(f"[given_poses] {key} must be an integer >= {low}, got {v!r}")

    whole("seed", 0)
    whole("n_poses", 1)
    for key in ("jitter_deg", "jitter_ang"):
        v = s.get(key, 0.0)
        if not isinstance(v, (int, float)) or isinstance(v, bool) or v < 0:
            raise ConfigError(f"[given_poses] {key} must be a number >= 0, got {v!r}")
    core_only = {"min_core_heavy", "mcs_timeout_s", "relax_unmapped", "analogue_poses_given", "first_pose_index"}
    used = core_only & set(cfg.get("poses", {}) or {})
    if used:
        raise ConfigError(
            f"[poses] {sorted(used)} configure the common-core copy, which [given_poses] does not do "
            "(every candidate keeps its own geometry): remove them"
        )


def register_methods() -> None:
    register(
        MethodSpec(
            "given_poses",
            "Given poses (every candidate)",
            "geometry",
            "search",
            # given_poses: pose k is ONE shared rigid motion of each candidate's own conformer
            geometry="rigid",
            asks_for="move every candidate's own conformer as one rigid set",
            step="poses",
            slot="candidate_poses",
            section="given_poses",
            knobs=GivenPosesKnobs,
            file_knobs=("file",),
            # The registered tier behind this method, so the GUI catalog can draw it and read its
            # declared facts (`tests/test_gui_pipeline.py::test_every_registered_tier_is_in_the_hierarchy`
            # requires every registered tier to be reachable from the catalog).
            tier="given_poses",
            order=26,
            exclusive=("docking", "bound_pose"),
            provides=("poses",),
            validate=_validate,
            hook=GivenPoses(),
            cost_model=lambda: "cannot say: no recorded timing (reads one file and applies rigid motions; no search)",
            summary=(
                "Every candidate keeps its own conformer; pose k is ONE shared rigid motion of all of them, "
                "so no common core is needed and a topology change can be paired."
            ),
            params=(
                Param("file", "path", required=True, help="SDF with one 3-D record per candidate, matched by name"),
                Param("seed", "int", required=True, help="seed of the shared rigid motions"),
                Param("n_poses", "int", 6, help="poses per candidate: the given conformer plus n_poses - 1 motions"),
                Param("jitter_deg", "float", 15.0, help="largest rotation (deg) of the shared motion"),
                Param("jitter_ang", "float", 0.5, help="largest shift (A) of the shared motion"),
                Param(
                    "pivot",
                    "choice",
                    "parent_centroid",
                    choices=PIVOTS,
                    help="the point the shared rotation turns about",
                ),
            ),
        )
    )
