"""Today's methods as registrations: the stages `smeltery run` executes, and the library tiers it does not yet.

Registration order is the catalog's hierarchy order (by rung, then execution); `order` is where `smeltery run`
executes each one. The builtins carry no `hook`: their code paths stay in `smeltery.planning` (docking, the pocket, the
two field-interaction tiers), and their registration is what the catalog, the steps, the CLI's validation and
input staging read. Their config rules beyond "a table of these keys" are the `smeltery.config` validators named in
`validate`, looked up when a config is validated.
"""

from __future__ import annotations

from collections.abc import Callable

from .. import config
from . import MethodSpec, register
from .catalog import Param, params_from_dataclass


def _excited_params() -> tuple:
    """The `[excited_states]` knobs a pipeline editor offers: the objective and the tier settings a config sets
    (smeltery.excited_run.TIER_KEYS); the defaults are `ExcitedStates`' own."""
    from smeltery.excited import ABSORPTION_MAX_RULES, GEOMETRY_OPTIMIZATIONS, PRESETS, SOLVENT_RESPONSES

    return (
        Param("target_nm", "float", required=True, help="rank by |lambda_max - target_nm|: closest is best"),
        Param("preset", "choice", optional=True, choices=tuple(PRESETS), help="method, functional and basis"),
        Param("solvent", "str", optional=True, help="IEF-PCM solvent name (ferric's); unset: vacuum"),
        Param(
            "solvent_response",
            "choice",
            "nonequilibrium",
            choices=SOLVENT_RESPONSES,
            help="optical (vertical absorption) or static dielectric in the response",
        ),
        Param("n_roots", "int", 6, help="excited states per conformer; 12 for the calibrated azo tier"),
        Param("n_conformers", "int", 3, help="conformers per molecule"),
        Param("seed", "int", 0xF00D, help="the conformer embedding seed"),
        Param(
            "geometry_optimization",
            "choice",
            "none",
            choices=GEOMETRY_OPTIMIZATIONS,
            help="pbe-svp relaxes each conformer first; the calibrated azo tier needs it",
        ),
        Param("band", "choice", "brightest", choices=tuple(ABSORPTION_MAX_RULES), help="which root is the band"),
        Param("f_bright", "float", 0.01, help="oscillator strength a root needs to count as bright"),
        Param("method", "str", optional=True, help="overrides the preset's method"),
        Param("functional", "str", optional=True, help="overrides the preset's functional"),
        Param("basis", "str", optional=True, help="overrides the preset's basis"),
    )


def _excited_check(cfg: dict) -> None:
    from smeltery.excited_run import validate  # late: excited_run imports smeltery.config

    validate(cfg)


def _calibration_check(cfg: dict) -> None:
    from smeltery.config import ConfigError

    if "calibration" in cfg and "excited_states" not in cfg:
        raise ConfigError("[calibration] corrects an absorption band: it needs [excited_states]")


def _config_check(name: str) -> Callable[[dict], None]:
    """A config validator from `smeltery.config`, looked up by name when called, so a patched one is the one run."""

    def check(cfg: dict) -> None:
        getattr(config, name)(cfg)

    check.__name__ = name
    return check


#: What the two SCF-convergence knobs and the iteration cap mean, shared by the RHF and KS-DFT tiers.
_SCF_HELP = {
    "energy_conv": "SCF energy convergence threshold given to ferric for both SCFs of every pose",
    "density_conv": "SCF density convergence threshold given to ferric for both SCFs of every pose",
    "max_iter": "SCF iteration cap; unset keeps ferric's own limit, and an SCF that does not converge is an error",
}


# Each cost text reads its numbers from the code that owns them (the calibration in `smeltery.cost`, the tier's
# own estimator), so it cannot drift from the model; only the surrounding wording lives here.


def _cost_dft() -> str:
    from .. import cost
    from ..tiers import FieldDftInteraction

    t = FieldDftInteraction()
    ref = cost.PBE_REFERENCE
    return (
        f"measured {t.functional} reference ({ref.n_atoms} atoms, {ref.n_basis_functions} bf: "
        f"{cost.PBE_REFERENCE_VACUUM_SECONDS:g} s vacuum + {cost.PBE_REFERENCE_FIELD_SECONDS:g} s in field) scaled by "
        f"nbf^2 x XC grid points; {t.functional} at {t.basis.upper()} only, otherwise cannot say; "
        "a LOWER BOUND for slower-converging chemistry"
    )


def _cost_rhf() -> str:
    from .. import cost

    cal = cost.rhf_calibration()
    return (
        f"measured {cal.reference_name} reference ({cal.reference_nbf} bf, {cal.reference_seconds:.3g} s per pose, "
        f"vacuum plus field RHF) scaled by (basis functions / {cal.reference_nbf})^{cal.exponent:.2f}; "
        f"{cal.basis.upper()} only, otherwise cannot say; assumes the reference's SCF iteration count"
    )


def _cost_gfn2() -> str:
    from ..tiers import Gfn2

    return f"{Gfn2().estimate_cost([])['kind']}; estimate_cost counts the runs, not seconds"


def _cost_forcefield() -> str:
    from ..tiers import ForceField

    return f"cannot say: {ForceField().estimate_cost([])['basis']}"


def _memory_dft() -> str:
    from ..tiers import FieldDftInteraction

    t = FieldDftInteraction()
    return (
        f"peak resident GB of the largest pose (AO cache + packed RI tensor), checked against memory_budget_gb "
        f"(default {t.memory_budget_gb:g}) before the first SCF; basis functions are counted for "
        f"{t.basis.upper()} only, otherwise cannot say"
    )


def builtin_specs() -> list[MethodSpec]:
    from ..tiers import GUESS_FROM, ON_SCF_FAILURE, FieldDftInteraction, FieldInteraction, PairedPoses

    return [
        MethodSpec(
            "structure",
            "Target structure",
            "input",
            "prep",
            asks_for="prepare a receptor and type the pocket's charges",
            declares_engines=("pdb2pqr",),
            declares_task="prepare",
            step="active_site",
            section="structure",
            file_knobs=("spec",),
            order=10,
            provides=("receptor", "field"),
            exclusive=("pocket",),
            extras=("docking",),
            validate=_config_check("_validate_structure"),
            summary="A .pdb, PDB id or AFDB accession, prepared into a receptor and a point-charge field.",
            params=(
                Param("spec", "str", required=True, help="a .pdb path, a PDB id or (afdb) a UniProt accession"),
                Param("provider", "choice", "pdb", choices=("pdb", "afdb"), help="afdb is PREDICTED: recorded"),
                Param("allow_network", "bool", False, help="fetch an id or accession; a local file never is"),
                Param("center", "vec3", optional=True, help="box centre, Angstrom; or reference_ligand"),
                Param("reference_ligand", "str", optional=True, help="HETATM RES[:CHAIN[:RESNUM]]; or center"),
                Param("pocket_cutoff", "float", required=True, help="Angstrom; no default: truncation is not monotone"),
                Param("chains", "str_list", optional=True, help="protein chains to keep (default all)"),
            ),
        ),
        MethodSpec(
            "pocket",
            "Pocket field",
            "input",
            "field",
            asks_for="read the pocket's point charges",
            declares_engines=("pdb2pqr",),
            declares_task="prepare",
            step="active_site",
            slot="field_source",
            section="pocket",
            file_knobs=("file",),
            order=40,
            needs=("poses",),
            provides=("field",),
            exclusive=("structure",),
            validate=_config_check("_validate_pocket"),
            summary="Point charges: a .pdb/.pqr file in the receptor's frame, or sites placed on the parent's pose 0.",
            params=(
                Param("file", "path", optional=True, help="a .pdb (via pdb2pqr30) or .pqr; or site"),
                Param("site", "sites", optional=True, help="charges `distance` A beyond parent atom `atom`"),
            ),
        ),
        MethodSpec(
            "docking",
            "Dock the parent (Vina)",
            "geometry",
            "search",
            asks_for="search the parent's poses",
            engine_note="follows the provider this run was built with, so no name is fixed here",
            step="active_site",
            slot="pose_source",
            section="docking",
            file_knobs=("receptor",),
            tier="docking",
            order=20,
            needs=("receptor",),
            provides=("parent_poses",),
            extras=("docking",),
            measures="dock_score",  # Docking.QUANTITY; the catalog said "docking_score", which nothing produces
            rank_evidence="an empirical search score, is_delta_g=False: paired_delta refuses to difference it",
            validate=_config_check("_validate_docking"),
            cost_model=lambda: (
                "cannot say: no Vina timing is recorded in smeltery, so estimate_cost gives no prediction"
            ),
            summary="Vina search for the PARENT only; analogues are paired to its poses, never docked.",
            params=(
                Param("receptor", "path", optional=True, help="prepared .pdbqt; comes from [structure] if present"),
                Param("box_center", "vec3", optional=True, help="A, receptor frame; from [structure] if present"),
                Param("box_size", "vec3", (24.0, 24.0, 24.0), help="Angstrom"),
                Param("seeds", "int_list", help="independent ETKDG embeddings; the budget lever", optional=True),
                Param(
                    "exhaustiveness",
                    "int",
                    optional=True,
                    help="Vina effort per seed (default 4); more moved redock RMSD less than seed noise: add seeds",
                ),
                Param(
                    "n_poses",
                    "int",
                    optional=True,
                    help="docked poses kept per seed; the seeds are pooled and analogues are paired to them",
                ),
            ),
        ),
        MethodSpec(
            "paired_poses",
            "Paired poses",
            "geometry",
            "pair",
            # tiers.PairedPoses._relax_unmapped: AddFixedPoint on every mapped atom, then the mapped
            # coordinates copied back
            geometry="holds_core",
            asks_for="copy the parent pose's common core into each analogue",
            step="poses",
            section="poses",
            knobs=PairedPoses,
            tier="paired_poses",
            required=True,
            order=30,
            provides=("poses",),
            cost_model=lambda: (
                "cannot say: estimate_cost gives no prediction (no recorded timing for its RDKit embeddings "
                "and common-core search)"
            ),
            summary="Analogue pose i copies parent pose i's common core exactly, so pose noise cancels in ddE.",
            params=params_from_dataclass(
                PairedPoses,
                {
                    "n_poses": "ETKDG poses of the parent; not used when the parent is docked",
                    "relax_unmapped": "MMFF-relax only the substituent; needed to pass PoseBusters",
                    "seed": "seed for the parent's ETKDG embeddings and their rigid jitter; a new seed draws new poses",
                    "jitter_deg": "largest random rotation (deg) per parent pose, as docked spread; unused if docked",
                    "jitter_ang": "largest random shift (A) per parent pose, mimicking docked spread; unused if docked",
                    "min_core_heavy": "fewest heavy atoms the common core may have; a smaller core refuses the pair",
                    "mcs_timeout_s": "seconds the core search may take; timing out refuses (10 is short for drugs)",
                    "first_pose_index": "index of pose 0 in the ensemble it was cut from; offsets the analogue seeds",
                },
            ),
        ),
        MethodSpec(
            "parity",
            "Electron parity",
            "check",
            "gate",
            # a gate: it counts electrons and passes or refuses
            geometry="reads",
            asks_for="count the electrons of every pose",
            declares_engines=(),
            declares_task="descriptors",
            engine_note="smeltery counts the electrons itself; no engine runs",
            order=50,
            needs=("poses",),
            implicit=True,
            summary="Refuses an odd electron count: the field-interaction tier is closed-shell RHF.",
        ),
        MethodSpec(
            "pocket_relax",
            "Pocket-aware relax (MMFF94 + wall)",
            "empirical",
            "recorded",
            # pocket_relax.relax_candidate: relaxes each pose in place holding core_atoms fixed, returned bit for bit
            geometry="holds_core",
            asks_for="minimise each substituent against a wall at the pocket charges",
            declares_engines=("rdkit",),
            declares_task="geometry_optimization",
            step="poses",
            section="pocket_relax",
            order=45,
            needs=("poses", "field"),
            validate=_config_check("_validate_pocket_relax"),
            summary="The relax ladder: each analogue's substituent is minimized with MMFF94 plus a wall against every "
            "pocket charge site (tier 1), then optionally with GFN2-xTB in the field plus the wall (tier 2), "
            "the common core held exactly. Paired poses only; opt-in. "
            "G10 field_clash stays the judge of the result.",
            params=(
                Param("wall_ang", "float", 1.75, help="A; sites closer than this to a free atom are penalized"),
                Param("k_kcal_per_ang2", "float", 100.0, help="kcal/mol/A^2 stiffness of the wall"),
                Param("xtb", "bool", False, help="tier 2: continue the relax with GFN2-xTB in the field (needs xtb)"),
                Param("xtb_max_iter", "int", 300, help="L-BFGS iterations per pose in tier 2"),
                Param("xtb_workers", "int", 4, help="poses relaxed in parallel in tier 2 (one xtb process each)"),
            ),
        ),
        MethodSpec(
            "field_clash",
            "Field clash",
            "check",
            "gate",
            # a gate: it measures distances and passes or refuses
            geometry="reads",
            asks_for="measure every pose atom against every pocket charge",
            declares_engines=(),
            engine_note="smeltery measures the distances itself; no engine runs",
            step="checks",
            section="field_clash",
            order=55,
            needs=("poses", "field"),
            validate=_config_check("_validate_field_clash"),
            summary="No pose atom may sit inside a pocket charge (< 1.0 A): a point-charge field has no repulsion, "
            "so the SCF would converge to a spurious dE_int. Runs by default even when not placed (place it to tune "
            "it); raises, or drops the pose index everywhere.",
            params=(
                Param("enabled", "bool", True, help="false switches the gate off; the run then records that it did"),
                Param(
                    "min_distance_ang",
                    "float",
                    1.0,
                    help="closest allowed atom-to-charge distance (A); 1.0 is inside a charge, crystal ligands "
                    "measure 1.9-2.1",
                ),
                Param(
                    "on_clash",
                    "choice",
                    "raise",
                    choices=("raise", "drop"),
                    help="raise stops the run; drop removes that pose index from EVERY candidate (pairing is "
                    "by index) and records it",
                ),
            ),
        ),
        MethodSpec(
            "posebusters",
            "PoseBusters",
            "check",
            "gate",
            # a gate: it checks each pose and passes or refuses
            geometry="reads",
            asks_for="check every pose for validity",
            declares_engines=(),
            engine_note="PoseBusters, which the engine registry does not key",
            step="checks",
            order=60,
            needs=("poses",),
            gate_key="posebusters",
            extras=("posebusters",),
            measures="pose_validity",
            summary="Every pose must pass; a failure stops the run, it never drops a candidate silently.",
        ),
        MethodSpec(
            "forcefield",
            "MMFF94 energy and strain",
            "empirical",
            "recorded",
            # tiers.ForceField._energies: minimizes a PRIVATE COPY for the strain number; the pose is only read
            geometry="reads",
            asks_for="energy and strain of every pose",
            step="checks",
            tier="forcefield",
            order=70,
            needs=("poses",),
            gate_key="forcefield",
            # MMFF94 writes E_mmff / E_mmff_relaxed: TOTAL energies, not the dE_int of the field tiers. It ranks
            # on nothing -- its strain is a gate when max_strain_kcal is set, and a descriptor otherwise.
            measures="E_mmff",
            rank_evidence=(
                "no correlation measured against any reference; force-field totals are not comparable across "
                "formulas and no systematic floor exists for them (docs/tiers/forcefield.md)"
            ),
            cost_model=_cost_forcefield,
            summary="Recorded per pose; a gate only when max_strain_kcal is set.",
            params=(Param("max_strain_kcal", "float", optional=True, help="kcal/mol; reject any pose above it"),),
        ),
        MethodSpec(
            "rescoring",
            "Rescoring",
            "empirical",
            "measure",
            engine_note="follows the provider this run was built with, so no name is fixed here",
            tier="rescoring",
            wired=False,
            needs=("poses",),
            measures="docking_score",
            rank_evidence="provider-dependent; Rescoring reports the provider's own is_delta_g per call",
            why_unwired="rank-only scores (is_delta_g=False) cannot be differenced; smeltery run has no stage for it",
        ),
        MethodSpec(
            "gfn2",
            "GFN2-xTB in the field",
            "semiempirical",
            "recorded",
            # a single point at the geometry given
            geometry="reads",
            asks_for="a GFN2 single point in the field and in vacuum",
            step="checks",
            tier="gfn2",
            order=80,
            needs=("poses", "field"),
            gate_key="xtb",
            # The tier writes E_gfn2, a TOTAL energy in the field -- not the dE_int the ab-initio tiers measure.
            # Declaring dE_int here put GFN2 on the same rigour ladder as PBE, as a cheaper estimate of the same
            # number, which it is not: it ranks on nothing.
            measures="E_gfn2",
            rank_evidence=(
                "Spearman 0.011 against DFT over a 3 kcal/mol span (n = 20, p = 0.96, 95% CI -0.434 to +0.451): "
                "no detectable ordering information (docs/tiers/gfn2.md)"
            ),
            cost_model=_cost_gfn2,
            summary="A gate on ionization state and gross failure, never a ranker (xtb-vs-DFT Spearman 0.011).",
        ),
        MethodSpec(
            "field_interaction",
            "Field interaction (ferric RHF)",
            "ab_initio",
            "measure",
            # a single point at the geometry given
            geometry="reads",
            asks_for="an RHF single point in the field and in vacuum",
            step="measure",
            slot="measure",
            section="field_interaction",
            knobs=FieldInteraction,
            tier="field_interaction",
            required=True,
            order=90,
            needs=("poses", "field"),
            provides=("dE_int",),
            measures="dE_int",
            ranks_on="dE_int",
            rank_evidence="dE_int is a difference at one geometry, so it compares across formulas (ferric #323)",
            validate=_config_check("_validate_measurement"),
            cost_model=_cost_rhf,
            summary="dE_int = E(in field) - E(vacuum) per pose: a difference, so it compares across formulas.",
            params=tuple(
                Param(
                    q.name,
                    "choice",
                    q.default,
                    choices=ON_SCF_FAILURE,
                    help="what a pose that fails every remedy rung does: raise stops the run; drop records it and "
                    "pairs over the poses that converged for both legs (cut min_pairs guards the count)",
                )
                if q.name == "on_scf_failure"
                else Param(
                    q.name,
                    "choice",
                    q.default,
                    choices=GUESS_FROM,
                    help="start an SCF from a converged density instead of a fresh guess (needs a ferric with "
                    "run_rhf(dm0=...)): leg = the field leg from the vacuum leg at the SAME geometry; pose = also "
                    "each pose from the previous one, sound only when poses are RIGID motions ([given_poses])",
                )
                if q.name == "guess_from"
                else q
                for q in params_from_dataclass(FieldInteraction, {"basis": "ferric basis set name", **_SCF_HELP})
            ),
            # Required, but satisfied by its alternative: a pipeline measures dE_int with RHF or with KS-DFT.
            exclusive=("field_dft_interaction",),
        ),
        MethodSpec(
            "field_dft_interaction",
            "Field interaction (ferric PBE + D3)",
            "ab_initio",
            "measure",
            # a single point at the geometry given
            geometry="reads",
            asks_for="a PBE + D3 single point in the field and in vacuum",
            step="measure",
            slot="measure",
            section="field_dft_interaction",
            knobs=FieldDftInteraction,
            tier="field_dft_interaction",
            order=100,
            needs=("poses", "field"),
            provides=("dE_int",),
            measures="dE_int",
            ranks_on="dE_int",
            rank_evidence="the same dE_int as field_interaction, from KS-DFT: a difference, and rankable",
            validate=_config_check("_validate_measurement"),
            cost_model=_cost_dft,
            memory_model=_memory_dft,
            params=params_from_dataclass(
                FieldDftInteraction,
                {
                    "basis": "ferric basis set name; the memory check counts basis functions for STO-3G only",
                    "functional": "libxc name ferric accepts; D3(BJ) is added separately, not by a -D3 suffix",
                    "memory_budget_gb": "refuse before the first SCF if the largest pose is predicted not to fit",
                    "require_free_gb": "refuse unless this much memory is actually free (unset: no check)",
                    "k_builder": (
                        "ferric exchange builder: unset leaves its default (a stored RI-K tensor), 'direct' "
                        "recomputes the integrals each Fock build, 'cosx' is chain-of-spheres, 'link' screens. "
                        "Changes cost, not the basis, so the numbers stay comparable -- but measure first: on a "
                        "429-bf anion 'direct' cut peak memory by 0.03 GB (nothing) while running 22% faster, "
                        "and 'cosx' ran over 2x longer without finishing "
                        "(docs/benchmarks/dft_k_builder_memory.md)"
                    ),
                    **_SCF_HELP,
                    "check_memory": "false skips the pre-SCF memory check, so memory_budget_gb is not enforced",
                },
            ),
            summary=(
                "The same dE_int as field_interaction, from KS-DFT instead of RHF. D3(BJ) is "
                "reported separately and cancels in dE_int at fixed geometry."
            ),
            exclusive=("field_interaction",),
        ),
        MethodSpec(
            "surface_esp",
            "Surface ESP",
            "ab_initio",
            "measure",
            tier="surface_esp",
            wired=False,
            needs=("poses",),
            measures="esp",  # the tier writes esp_surface_min/max and n_buried; see test_catalog_conformance
            why_unwired="a library tier; smeltery run has no stage for it",
        ),
        MethodSpec(
            "qmmm",
            "QM/MM single point",
            "embedded_qm",
            "measure",
            tier="qmmm",
            wired=False,
            needs=("poses",),
            measures="dE_int",  # the tier writes E_qmmm/E_qm_embedded/E_mm; see test_catalog_conformance
            why_unwired="needs MM parameters and a QM partition of a whole-structure pose; not in smeltery run",
        ),
        MethodSpec(
            "designability",
            "Designability (property drift, SA)",
            "designable",
            "measure",
            # Descriptors of the SMILES, so it needs no pose and no field: the parent comes from the run itself.
            tier="designability",
            wired=False,
            measures="designability",  # the tier writes 12 descriptors; see test_catalog_conformance
            rank_evidence="a counterweight to dE_int, which rewards added atoms; it gates nothing and ranks nothing",
            why_unwired="a library tier; smeltery run has no stage for it",
            summary=(
                "Drift from the parent in MW, logP, TPSA, QED and synthetic accessibility. "
                "A counterweight to dE_int, which rewards added atoms; it gates nothing."
            ),
        ),
        MethodSpec(
            "excited_states",
            "Excited states (TDDFT / RPA / CIS / GW-BSE / ΔSCF)",
            "ab_initio",
            "measure",
            asks_for="singlet excitations per conformer",
            tier="excited_states",
            section="excited_states",
            step="measure",
            order=95,
            exclusive=("field_interaction", "field_dft_interaction"),
            # Two different quantities, which is why the declaration is two fields: the tier measures a band
            # (lambda_max_nm, in nm), and the cut consumes the derived distance from the target band.
            measures="lambda_max_nm",
            ranks_on="target_offset_nm",
            rank_evidence=(
                "ranked by |lambda_max - target_nm| (smeltery.excited_run), which needs a floor: the tier's "
                "measured one, a [calibration] step's, or an explicit [cut] floor"
            ),
            provides=("target_offset_nm",),
            validate=_excited_check,
            params=_excited_params(),
            summary=(
                "Singlet excitation energies, oscillator strengths and an absorption maximum per conformer, via "
                "ferric run_tddft (TDDFT, RPA/TDHF, CIS) / run_bse_tda (G0W0-BSE), or S1 alone by ΔSCF. In a "
                "pipeline it replaces the pocket: candidates are ranked by |lambda_max - target_nm| "
                "(smeltery.excited_run), which needs a floor: the tier's measured one (docs/tiers/excited_states.md), "
                "one a [calibration] step measures against lab bands, or an explicit [cut] floor."
            ),
        ),
        MethodSpec(
            "calibration",
            "Calibration against lab bands (delta shift)",
            "decision",
            "measure",
            asks_for="the reference dyes, for the shift against their lab bands",
            declares_engines=("ferric",),
            declares_task="excited_states",
            section="calibration",
            step="measure",
            order=96,
            file_knobs=("reference",),
            needs=("target_offset_nm",),
            validate=_calibration_check,
            params=(
                Param(
                    "reference",
                    "path",
                    required=True,
                    help="CSV of lab bands: name,smiles,lambda_max_nm[,class][,source]; dyes that are not candidates",
                ),
                Param("max_loo_spread_nm", "float", 5.0, help="how far leaving one dye out may move the shift"),
                Param("min_references", "int", 5, help="fewer reference dyes than this fails the coverage check"),
            ),
            summary=(
                "Computes reference dyes with the excited-state method, adds the mean lab-minus-computed shift to "
                "every band, and replaces the floor by the leave-one-out error. Records four pass/fail checks "
                "(constant shift, leave-one-out stability, per-class residuals, coverage); a class the shift does "
                "not fit adds its residual to the uncertainty of the candidates nearest it "
                "(smeltery.excited_calibration)."
            ),
        ),
        MethodSpec(
            "cut",
            "Paired cut",
            "decision",
            "rank",
            # arithmetic over measurements already taken
            geometry="reads",
            asks_for="rank the paired ddE against the parent",
            declares_engines=(),
            declares_task="rank",
            engine_note="smeltery does the arithmetic itself; no engine runs",
            step="cut",
            section="cut",
            required=True,
            order=200,
            needs=("dE_int",),
            provides=("survivors",),
            validate=_config_check("_validate_cut"),
            summary="Ranks paired ddE against the parent; never orders what the uncertainty cannot separate.",
            params=(
                Param("keep", "int", required=True, min=1, help="analogues to keep (1..number of analogues)"),
                Param(
                    "z",
                    "float",
                    2.0,
                    min=0.5,
                    unit="standard errors",
                    help="resolution in standard errors; below 0.5 the cut orders pairs its own uncertainty "
                    "covers, which is the one thing it exists not to do",
                ),
                Param(
                    "floor",
                    "float",
                    optional=True,
                    min=0.0,
                    unit="kcal/mol",
                    help="kcal/mol; required while the tier's floor is unmeasured. A systematic error is a "
                    "magnitude: a negative floor is satisfied by every pair, so the cut could never refuse",
                ),
                Param(
                    "floor_applies_to",
                    "choice",
                    optional=True,
                    choices=("absolute", "difference"),
                    help="which kind of error this floor bounds (smeltery.floor): 'difference' bounds a "
                    "difference taken under one condition, which is what the paired cut compares, and "
                    "'absolute' bounds one value and is larger by roughly sqrt(n). Recorded, not guessed: a "
                    "floor whose kind is not stated is reported as undeclared rather than assumed to be right",
                ),
                Param(
                    "min_pairs",
                    "int",
                    optional=True,
                    min=2,
                    unit="paired poses",
                    help="fewest paired poses to rank an analogue once failed SCFs dropped poses (default 3 "
                    "then); one pair has no standard error, so it cannot be ranked",
                ),
            ),
        ),
    ]


def register_builtins() -> None:
    for spec in builtin_specs():
        register(spec)
