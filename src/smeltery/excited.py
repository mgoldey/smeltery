"""Excited states: a tier over five method families (TDDFT, RPA, CIS, GW-BSE, ΔSCF) backed by ferric.

The methods, which ferric call backs each, and the ones declared but not implemented are in
`smeltery.excited_methods` (`METHODS`). Linear-response methods go to ferric's `run_tddft` / `run_bse_tda` /
`run_bse_full` and give the lowest `n_roots` roots with oscillator strengths; ΔSCF is built from ferric's SCF
solvers and gives S1 only.

The near-term use is the absorption of dyes and dark quenchers (BHQ-type azo chromophores), checked against a
collaborator's measured absorption maxima. The tier computes, per candidate and per conformer, the lowest
`n_roots` singlet excitations and their length-gauge oscillator strengths, and reduces each conformer's spectrum to
a few scalars the rest of smeltery (and a model) can use:

* `lambda_max_nm` -- the absorption maximum, read by default as the BRIGHTEST root whose wavelength lies in
  `window_nm` (`absorption_max`), or with `band="first"` as the lowest-energy root there with `f >= f_bright`; NaN
  when no root in the window is bright enough. This is a stick-spectrum reading, not a broadened band maximum: the
  rule is recorded with the value (`ABSORPTION_MAX_RULES`).
* `E_max_eV`, `f_max` -- that root's energy and oscillator strength.
* `S1_eV`, `f_S1` -- the lowest root, bright or not (a dark S1 below a bright S2 is common in azo dyes).

Every conformer is one `per_pose` sample, so a candidate's value is a conformer MEAN with its SEM -- the per-point
noise the proposer's Gaussian process reads. That SEM is conformer spread only: it says nothing about the method's
systematic error. `systematic_floor` is None (unmeasured) except for a calculation compared against measured spectra
with exactly its settings (`CALIBRATED_FLOORS`: TDA-B3LYP/def2-SVP in IEF-PCM, 12+ roots, `geometry_optimization=
"pbe-svp"`, `band="first"`, `f_bright=0.1`; 31 nm on 13 azo dyes). By default conformers are ETKDG + MMFF in
vacuum, unweighted, with no optimisation at the excited-state method's own level. Each of those moves an azo dye's
band by tens of nm; they are the known limits of this tier, not hidden ones.

Solvent is opt-in: `solvent=` (a ferric solvent name or a dielectric constant) solvates the reference and adds the
IEF-PCM linear response of the solvent to the excitation (`solvent_response="nonequilibrium"`, the default, at the
optical dielectric; `"equilibrium"` at the static one; ferric's `run_tddft(solvent=, pcm_solvation=,
pcm_eps_optical=)`). Geometries stay the vacuum conformers, there is no state-specific relaxation, and `drpa`,
`bse-tda` and `bse` have no solvent. A solvated and a vacuum label are different tiers: the
solvent is part of `method_tier()["id"]`.

The method TIER is a named preset (`PRESETS`) or an explicit method/functional/basis triple; `method_tier()` is the
identity a record carries, so labels computed at different levels are never silently pooled.

The full spectra (every root, every conformer) are kept on the tier in `spectra[name]` and, when a run passes a
context dict, in `ctx["excited_states"][name]`; `excited_record.from_candidate` turns them into the per-molecule
record a model trains on.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import ClassVar

import numpy as np

from . import excited_methods
from .excited_methods import ExcitedMethod, implemented_methods, resolve, run_delta_scf
from .model import Candidate, Pose

#: eV * nm for a photon (hc), so lambda[nm] = HC_EV_NM / E[eV].
HC_EV_NM = 1239.841984
HARTREE_TO_EV = 27.211386245988
#: How `lambda_max_nm` is read off a conformer's roots, by `band` (`absorption_max(rule=)`); recorded with every value.
ABSORPTION_MAX_RULES: dict[str, str] = {
    "brightest": "brightest root with wavelength in window_nm and f >= f_bright (stick spectrum, no broadening)",
    "first": "lowest-energy root with wavelength in window_nm and f >= f_bright (stick spectrum, no broadening)",
}
ABSORPTION_MAX_RULE = ABSORPTION_MAX_RULES["brightest"]
#: How the conformers a spectrum is averaged over are made; recorded with every result.
GEOMETRY = (
    "ETKDGv3 + MMFF94 in vacuum, heavy-atom RMS prune 0.5 A, unweighted conformer mean; "
    "unspecified acyclic double bonds (azo N=N, C=C, C=N) set to E"
)

#: Optional geometry refinement of each conformer before its spectrum is computed. "pbe-svp" is the recipe the
#: calibration against measured dye spectra used: a vacuum PBE/def2-SVP optimization (ferric `run_optimize`). On the
#: first twelve azo (dye, solvent) pairs of that calibration it cut the mean absolute error of the first bright
#: root from 86 nm (MMFF94 geometries) to 38 nm; that is interim, small and uncertain, not a validated floor.
GEOMETRY_OPTIMIZATIONS = ("none", "pbe-svp")
GEOMETRY_OPTIMIZATION_STEP = (
    "each conformer then optimized at PBE/def2-SVP in vacuum (ferric run_optimize, energy convergence 1e-5 Ha, "
    "at most 150 steps); a conformer that does not converge is refused"
)
OPTIMIZATION_MAX_STEPS = 150

#: Systematic floors measured against experiment, as `(settings that must match, {quantity: floor})`. A tier whose
#: settings differ in any listed key has no measured floor (`systematic_floor` is None): the number belongs to the
#: calculation that was compared, not to the preset name.
#:
#: Measured 2026-12-16 on 13 azo dyes (22-28 heavy atoms) in 7 solvents, 29 dye-solvent pairs, against the azo
#: subset of the Joung et al. chromophore database (figshare 10.6084/m9.figshare.12045567.v3); ferric 0.1.0rc14.
#: Per dye (solvent-averaged): MAE 31.0 nm, mean signed error +6.7 nm, Spearman +0.60 (permutation p 0.017). The
#: floor is that MAE. It is in-sample (the same 13 dyes) and one chromophore family; see
#: docs/tiers/excited_states.md and campaigns/azo_calib/README.md. The same calculation on MMFF94 geometries gave
#: MAE 111 nm and no rank signal, and the brightest-root rule was worse than `first` (examples/azo_dye_demo.py).
CALIBRATED_FLOORS: tuple[tuple[dict, dict[str, float]], ...] = (
    (
        {
            "method": "tda",
            "functional": "b3lyp",
            "basis": "def2-svp",
            "band": "first",
            "f_bright": 0.1,
            "geometry_optimization": "pbe-svp",
            "conformer_weighting": "uniform",
            "solvent_response": "nonequilibrium",
            "solvated": True,
            "min_n_roots": 12,
        },
        {"lambda_max_nm": 31.0},
    ),
)
OPTIMIZATION_E_CONV = 1e-5

#: Per-pose quantities the tier writes, and their units.
QUANTITIES: dict[str, str] = {
    "lambda_max_nm": "nm",
    "E_max_eV": "eV",
    "f_max": "dimensionless",
    "S1_eV": "eV",
    "f_S1": "dimensionless",
}

#: `ExcitedStates.bse_solver`: ferric's dense BSE (every root) or its matrix-free Davidson (the lowest n_roots).
BSE_SOLVERS = ("dense", "davidson")
#: `ExcitedStates.bse_solvent_model`: how an IEF-PCM solvent enters a BSE (ferric's run_bse_tda docstring).
BSE_SOLVENT_MODELS = ("response", "state-specific", "state-specific-cohsex")

#: Methods the tier can run (`excited_methods.METHODS` has every row, with the unimplemented ones and why).
#: "tda"/"casida"/"cis"/"rpa" go to `ferric.run_tddft` ("cis" and "rpa" are its HF-reference TDA and full response);
#: "drpa" is `run_tddft(method="casida", kernel="hartree")` (the Coulomb-only response, HF reference);
#: "bse-tda" goes to `ferric.run_bse_tda` and "bse" to `ferric.run_bse_full` (G0W0 quasiparticles on an RHF
#: reference, closed shell only; the second keeps the B block);
#: "delta-scf" is `excited_methods.run_delta_scf`.
METHODS = implemented_methods()
SOLVENT_RESPONSES = ("nonequilibrium", "equilibrium")

#: Named method tiers, cheapest first. A preset is a starting point, not a recommendation measured on dyes: no
#: preset here has been compared against a measured absorption maximum yet.
PRESETS: dict[str, dict] = {
    # a smoke tier for tests and plumbing: CIS overestimates valence excitations by 1-2 eV
    "cis-sto3g": {"method": "tda", "functional": None, "basis": "sto-3g", "auxbasis": "def2-universal-jkfit"},
    "tda-b3lyp-svp": {"method": "tda", "functional": "b3lyp", "basis": "def2-svp", "auxbasis": "def2-universal-jkfit"},
    "tda-pbe0-svp": {"method": "tda", "functional": "pbe0", "basis": "def2-svp", "auxbasis": "def2-universal-jkfit"},
    # range-separated: the usual choice for charge-transfer-flavoured dye bands
    "tda-camb3lyp-svp": {
        "method": "tda",
        "functional": "HYB_GGA_XC_CAM_B3LYP",
        "basis": "def2-svp",
        "auxbasis": "def2-universal-jkfit",
    },
    "bse-tda-svp": {"method": "bse-tda", "functional": None, "basis": "def2-svp", "auxbasis": "def2-svp-ri"},
    "bse-svp": {"method": "bse", "functional": None, "basis": "def2-svp", "auxbasis": "def2-svp-ri"},
    "rpa-svp": {"method": "rpa", "functional": None, "basis": "def2-svp", "auxbasis": "def2-universal-jkfit"},
    "drpa-svp": {"method": "drpa", "functional": None, "basis": "def2-svp", "auxbasis": "def2-universal-jkfit"},
    # state-specific: S1 only, no oscillator strength
    "delta-scf-hf-sto3g": {"method": "delta-scf", "functional": None, "basis": "sto-3g", "auxbasis": None},
    "delta-scf-b3lyp-svp": {"method": "delta-scf", "functional": "b3lyp", "basis": "def2-svp", "auxbasis": None},
}


class ExcitedStateError(RuntimeError):
    """A candidate's excited states could not be computed (embedding failed, an unsupported method/system pair)."""


@dataclass(frozen=True)
class Spectrum:
    """One conformer's roots, ascending in energy: energies in eV, length-gauge oscillator strengths."""

    energies_eV: tuple[float, ...]
    oscillator_strengths: tuple[float, ...]

    def __post_init__(self) -> None:
        if len(self.energies_eV) != len(self.oscillator_strengths):
            raise ValueError("one oscillator strength per root")


def absorption_max(
    spec: Spectrum,
    window_nm: tuple[float, float] = (250.0, 1000.0),
    f_bright: float = 0.01,
    rule: str = "brightest",
) -> tuple[float, float, float]:
    """`(lambda_nm, E_eV, f)` of one root inside `window_nm` with `f >= f_bright`; NaNs when there is none.

    `rule="brightest"` takes the root with the largest `f`; `rule="first"` takes the lowest-energy one (the reddest
    bright band). On azo dyes `first` with `f_bright=0.1` was the closer reading of the measured band: a bright
    UV root can outshine the visible pi->pi* one (`CALIBRATED_FLOORS`)."""
    if rule not in ABSORPTION_MAX_RULES:
        raise ValueError(f"rule must be one of {sorted(ABSORPTION_MAX_RULES)}, got {rule!r}")
    lo, hi = window_nm
    best = None
    for e, f in sorted(zip(spec.energies_eV, spec.oscillator_strengths, strict=True)):
        if e <= 0 or not math.isfinite(e):
            continue
        lam = HC_EV_NM / e
        if lo <= lam <= hi and f >= f_bright:
            if rule == "first":
                return (lam, e, f)
            if best is None or f > best[2]:
                best = (lam, e, f)
    return best if best is not None else (math.nan, math.nan, math.nan)


def _default_unspecified_double_bonds_to_e(mol) -> int:
    """Set every unspecified, acyclic double-bond stereo (azo N=N, C=C, C=N) to E (trans). ETKDG otherwise embeds
    either geometry by seed -- measured: 2 of 12 seeds gave a cis azo (CNNC 0 deg) for an unspecified SMILES -- and
    a cis azo dye absorbs far from its trans form, so an unspecified bond must never be left to chance. A SMILES
    that states the stereo (`/N=N\\`) is untouched. Returns how many bonds were defaulted."""
    from rdkit import Chem

    n = 0
    for si in Chem.FindPotentialStereo(mol):
        if si.type != Chem.StereoType.Bond_Double or si.specified != Chem.StereoSpecified.Unspecified:
            continue
        ctrl = list(si.controllingAtoms)
        if len(ctrl) < 4:
            continue
        a, b = ctrl[0], ctrl[2]
        bond = mol.GetBondWithIdx(si.centeredOn)
        if bond.IsInRing():
            continue
        bond.SetStereoAtoms(int(a), int(b))
        bond.SetStereo(Chem.BondStereo.STEREOTRANS)
        n += 1
    return n


def conformers(smiles: str, n: int, seed: int, prune_rms_ang: float = 0.5) -> list[Pose]:
    """Up to `n` ETKDG + MMFF conformers (heavy-atom RMS-pruned), in `gates.mol_with_h` atom order. Deterministic in
    `seed`. Fewer than `n` come back when pruning merges them (a rigid dye has few distinct conformers)."""
    return conformers_with_energies(smiles, n, seed, prune_rms_ang)[0]


def conformers_with_energies(
    smiles: str, n: int, seed: int, prune_rms_ang: float = 0.5
) -> tuple[list[Pose], list[float] | None]:
    """`conformers` and each one's MMFF94 energy (kcal/mol), in the same order; None for the energies when MMFF has no
    parameters for the molecule (the geometries are then ETKDG's, unoptimized)."""
    from rdkit.Chem import AllChem

    from .gates import mol_with_h

    try:
        mol = mol_with_h(smiles)
    except ValueError as e:
        raise ExcitedStateError(str(e)) from None
    _default_unspecified_double_bonds_to_e(mol)
    params = AllChem.ETKDGv3()
    params.randomSeed = int(seed)
    params.pruneRmsThresh = float(prune_rms_ang)
    ids = list(AllChem.EmbedMultipleConfs(mol, numConfs=int(n), params=params))
    if not ids:
        raise ExcitedStateError(f"ETKDG could not embed {smiles!r}")
    energies: list[float] | None = None
    try:
        out = AllChem.MMFFOptimizeMoleculeConfs(mol, maxIters=2000)
        energies = [float(e) for _, e in out]
    except Exception:  # noqa: BLE001 - no MMFF parameters: the ETKDG geometry is kept, as structure.from_smiles does
        pass
    symbols = tuple(a.GetSymbol() for a in mol.GetAtoms())
    poses = [Pose(symbols, np.asarray(mol.GetConformer(i).GetPositions(), dtype=float)) for i in ids]
    return poses, energies if energies is not None and len(energies) == len(poses) else None


#: kcal/mol per kelvin (the molar gas constant), for the Boltzmann weights of MMFF energies.
KCAL_PER_MOL_K = 0.0019872041
CONFORMER_WEIGHTINGS = ("uniform", "mmff-boltzmann")


def boltzmann_weights(energies_kcal: list[float], temperature_K: float) -> list[float]:
    """Normalized Boltzmann weights exp(-(E_i - E_min) / kT) of conformer energies (kcal/mol)."""
    e0 = min(energies_kcal)
    w = [math.exp(-(e - e0) / (KCAL_PER_MOL_K * temperature_K)) for e in energies_kcal]
    z = sum(w)
    return [x / z for x in w]


def _net_charge(smiles: str) -> int:
    from rdkit import Chem

    mol = Chem.MolFromSmiles(smiles)
    return 0 if mol is None else sum(a.GetFormalCharge() for a in mol.GetAtoms())


@dataclass
class ExcitedStates:
    """Singlet excitations per conformer via ferric. See the module docstring for what each quantity means.

    `preset` fills method/functional/basis/auxbasis from `PRESETS`; explicit fields override it. A candidate that
    already has poses is computed on them (so a pose tier upstream decides the geometry); one without is given
    `n_conformers` ETKDG + MMFF conformers here."""

    #: An excitation energy is already a difference between two states at one geometry, so a shift of it between
    #: an analogue and the parent means something. A bare assignment, never an annotated one: an annotation would
    #: make it a dataclass field, hence a config knob. What a pipeline ranks on here is not this difference but the
    #: distance from a target band (`smeltery.excited_run`), which is a derived quantity (`ranks_on`).
    is_delta_g = True

    preset: str | None = None
    method: str | None = None
    functional: str | None = None
    basis: str | None = None
    auxbasis: str | None = None
    n_roots: int = 6
    n_conformers: int = 3
    seed: int = 0xF00D
    window_nm: tuple[float, float] = (250.0, 1000.0)
    f_bright: float = 0.01
    name: str = "excited_states"
    engines: ClassVar[tuple[str, ...]] = ("ferric", "rdkit")  # ferric for the states, RDKit for conformers
    #: Vertical excitations. The geometry optimization this tier may run first is an item of its own
    #: (`excited_run.geometry_reuse`), keyed as `geometry_optimization`, so the two never share an entry.
    task: ClassVar[str] = "excited_states"
    #: Implicit solvent for `tda`/`casida`: a ferric solvent name or a dielectric constant (None = vacuum).
    solvent: str | float | None = None
    #: "nonequilibrium" (optical epsilon, vertical absorption), "equilibrium" (static).
    solvent_response: str = "nonequilibrium"
    #: n^2 of a solvent given as a number (named solvents use ferric's table).
    solvent_optical_epsilon: float | None = None
    #: How the conformers of one molecule are combined into its label: "uniform" (each counts once; the default, and
    #: what every earlier record is) or "mmff-boltzmann" (weights exp(-(E - Emin)/kT) of the conformers' MMFF94
    #: energies at `temperature_K`; needs the conformers this tier embeds, which carry those energies).
    conformer_weighting: str = "uniform"
    temperature_K: float = 298.15
    #: "none" (the conformers as embedded; the default, and what every earlier record is) or "pbe-svp" (each conformer
    #: optimized at PBE/def2-SVP in vacuum first; see `GEOMETRY_OPTIMIZATIONS`). The optimized geometries are kept in
    #: `optimized_poses`; a pose handed in by an upstream tier is optimized too, and left unchanged in `cand.poses`.
    geometry_optimization: str = "none"
    #: How `lambda_max_nm` is read: "brightest" root (the default, and every earlier record) or "first", the
    #: lowest-energy bright root (`ABSORPTION_MAX_RULES`).
    band: str = "brightest"
    #: GW-BSE only: "dense" (every root of the dense matrices, the first `n_roots` kept; the default, and every
    #: earlier record) or "davidson" (matrix-free, only the lowest `n_roots`; ferric >= 0.1.0rc15). The two agree to
    #: ferric's Davidson tolerance, so the solver is recorded in the settings but is not part of the tier id.
    bse_solver: str = "dense"
    #: GW-BSE with a solvent only: how the solvent enters (`BSE_SOLVENT_MODELS`; ferric >= 0.1.0rc15). "response"
    #: (the default) adds only the PCM response term to the BSE kernel; "state-specific" also shifts each orbital
    #: by its diagonal polarisation self-energy and screens the electron-hole attraction; "state-specific-cohsex"
    #: replaces that self-energy by the static COHSEX sum over the window. Different models are different tiers.
    bse_solvent_model: str = "response"
    #: ΔSCF only: the promotion HOMO-h -> LUMO+p as `(h, p)`; `(0, 0)` is HOMO -> LUMO.
    delta_scf_transition: tuple[int, int] = (0, 0)
    #: ΔSCF only: a mixed state closer than this to the ground state (eV) has collapsed and is refused.
    delta_scf_collapse_eV: float = 0.05
    #: `{candidate name: [Spectrum per pose]}`, filled by `run`.
    spectra: dict[str, list[Spectrum]] = field(default_factory=dict)
    #: ΔSCF only: `{candidate name: [{E0_Ha, E_mixed_Ha, E_triplet_Ha, S1_eV, T1_eV} per pose]}`, filled by `run`.
    delta_scf: dict[str, list[dict]] = field(default_factory=dict)
    #: `{candidate name: [MMFF94 kcal/mol per pose]}` and the normalized Boltzmann weights (weighted only); by `run`.
    conformer_energies: dict[str, list[float]] = field(default_factory=dict)
    weights: dict[str, list[float]] = field(default_factory=dict)
    #: `{candidate name: [optimized Pose per pose]}` when `geometry_optimization` is on; by `run`.
    optimized_poses: dict[str, list[Pose]] = field(default_factory=dict)
    #: Where optimized geometries are reused from: None (optimize every pose), or a callable
    #: `(pose, charge, recipe, optimize) -> Pose` that returns a stored optimization of the same input pose or calls
    #: `optimize()` (`excited_run.geometry_reuse`). The geometry does not depend on the excited-state method, so every
    #: method of one molecule shares it. Not a setting: it changes where a geometry comes from, never what it is.
    geometry_reuse: object = field(default=None, compare=False, repr=False)

    def __post_init__(self) -> None:
        if self.preset is not None and self.preset not in PRESETS:
            raise ValueError(f"unknown preset {self.preset!r}; known: {sorted(PRESETS)}")
        base = dict(PRESETS[self.preset]) if self.preset is not None else {}
        self.method = self.method or base.get("method") or "tda"
        if self.functional is None:
            self.functional = base.get("functional")
        self.basis = self.basis or base.get("basis") or "def2-svp"
        spec = resolve(self.method)  # unknown: ValueError; declared but unimplemented: ExcitedMethodUnavailable
        if spec.states == "state":
            self.auxbasis = None  # an SCF-only method fits no auxiliary basis of its own
        else:
            self.auxbasis = self.auxbasis or base.get("auxbasis") or "def2-universal-jkfit"
        if spec.family != "gw-bse" and (self.bse_solver != "dense" or self.bse_solvent_model != "response"):
            raise ValueError("bse_solver / bse_solvent_model are for methods bse-tda and bse")
        if self.bse_solver not in BSE_SOLVERS:
            raise ValueError(f"bse_solver must be one of {BSE_SOLVERS}, got {self.bse_solver!r}")
        if self.bse_solvent_model not in BSE_SOLVENT_MODELS:
            raise ValueError(f"bse_solvent_model must be one of {BSE_SOLVENT_MODELS}, got {self.bse_solvent_model!r}")
        if self.bse_solvent_model != "response" and self.solvent is None:
            raise ValueError("bse_solvent_model needs solvent=")
        if spec.functional == "forbidden" and self.functional is not None:
            raise ValueError(f"{self.method} runs on an RHF reference; it takes no functional")
        if spec.functional == "required" and self.functional is None:
            raise ValueError(f"{self.method} needs a functional")
        if self.n_roots < 1 or self.n_conformers < 1:
            raise ValueError("n_roots and n_conformers must be positive")
        if self.conformer_weighting not in CONFORMER_WEIGHTINGS:
            raise ValueError(
                f"conformer_weighting must be one of {CONFORMER_WEIGHTINGS}, got {self.conformer_weighting!r}"
            )
        if self.band not in ABSORPTION_MAX_RULES:
            raise ValueError(f"band must be one of {sorted(ABSORPTION_MAX_RULES)}, got {self.band!r}")
        if self.geometry_optimization not in GEOMETRY_OPTIMIZATIONS:
            raise ValueError(
                f"geometry_optimization must be one of {GEOMETRY_OPTIMIZATIONS}, got {self.geometry_optimization!r}"
            )
        if not self.temperature_K > 0:
            raise ValueError(f"temperature_K must be positive, got {self.temperature_K!r}")
        if self.conformer_weighting == "uniform" and self.temperature_K != 298.15:
            raise ValueError("temperature_K only matters with conformer_weighting='mmff-boltzmann'")
        h, p = self.delta_scf_transition
        if int(h) < 0 or int(p) < 0:
            raise ValueError("delta_scf_transition is (h, p) for HOMO-h -> LUMO+p, both >= 0")
        self.delta_scf_transition = (int(h), int(p))
        if spec.name != "delta-scf" and (self.delta_scf_transition != (0, 0) or self.delta_scf_collapse_eV != 0.05):
            raise ValueError("delta_scf_transition / delta_scf_collapse_eV are for method delta-scf")
        if self.solvent is None:
            if self.solvent_optical_epsilon is not None or self.solvent_response != "nonequilibrium":
                raise ValueError("solvent_response / solvent_optical_epsilon need solvent=")
        elif not spec.solvent:
            supported = sorted(m.name for m in excited_methods.METHODS.values() if m.implemented and m.solvent)
            raise ValueError(f"{self.method} has no implicit-solvent response; use one of {supported}")
        elif self.solvent_response not in SOLVENT_RESPONSES:
            raise ValueError(f"solvent_response must be one of {SOLVENT_RESPONSES}, got {self.solvent_response!r}")

    # ---- the Tier protocol ----------------------------------------------------------------------------------

    @property
    def spec(self) -> ExcitedMethod:
        """This tier's row in `excited_methods.METHODS`."""
        return excited_methods.METHODS[self.method]

    def method_tier(self) -> dict:
        """The level of theory a label was computed at: what a record carries so labels from different tiers are
        never pooled by accident. `id` is a stable short key (`<calculation>-<functional>/<basis>`) naming the
        calculation ferric runs, so `cis` and `tda` without a functional (one and the same call) share an id, as do
        `rpa` and `casida` without one. `method` keeps the name that was asked for, `family` its family."""
        spec = self.spec
        # a non-default kernel is a different calculation from the method it is solved with: drpa is not casida
        calc = self.method if spec.ferric_kernel else (spec.ferric_method or self.method)
        fn = self.functional.lower() if self.functional else "hf"
        if spec.family == "gw-bse":  # the quasiparticles' starting point: G0W0@HF, or G0W0@KS with a functional
            fn = f"g0w0@{fn}"
        if spec.name == "delta-scf" and self.delta_scf_transition != (0, 0):
            calc = "delta-scf[h-{}->l+{}]".format(*self.delta_scf_transition)
        solv = "" if self.solvent is None else f"+{self._solvent_tag()}"
        boltz = "" if self.conformer_weighting == "uniform" else f"+boltz[{self.temperature_K:g}K]"
        opt = "" if self.geometry_optimization == "none" else f"+opt[{self.geometry_optimization}]"
        band = "" if self.band == "brightest" else f"+band[{self.band}]"
        out = {
            "id": f"{calc}-{fn}/{self.basis.lower()}{solv}{boltz}{opt}{band}",
            "preset": self.preset,
            "method": self.method,
            "family": spec.family,
            "functional": self.functional,
            "basis": self.basis,
            "auxbasis": self.auxbasis,
            "n_roots": self.n_roots if spec.states == "roots" else None,
            "spin": "singlet",
            "transition": list(self.delta_scf_transition) if spec.name == "delta-scf" else None,
            "solvent": self._solvent_record(),
        }
        if self.conformer_weighting != "uniform":  # absent for the default, so every earlier record is unchanged
            out["conformers"] = {"weighting": self.conformer_weighting, "temperature_K": self.temperature_K}
        if self.geometry_optimization != "none":  # likewise absent by default
            out["geometry_optimization"] = self.geometry_optimization
        return out

    def geometry_recipe(self) -> str:
        """How the geometries behind a label were made: `GEOMETRY`, plus the optimization step when it is on."""
        if self.geometry_optimization == "none":
            return GEOMETRY
        return f"{GEOMETRY}; {GEOMETRY_OPTIMIZATION_STEP}"

    def _solvent_tag(self) -> str:
        model = "" if self.bse_solvent_model == "response" else f",{self.bse_solvent_model}"
        return f"pcm[{str(self.solvent).lower()},{self.solvent_response}{model}]"

    def _solvent_record(self) -> dict | None:
        if self.solvent is None:
            return None
        return {
            "model": "IEF-PCM",
            "solvent": self.solvent,
            "response": self.solvent_response,
            "optical_epsilon": self.solvent_optical_epsilon,
            # only for a GW-BSE tier, so every TDDFT record is unchanged
            **({"bse_model": self.bse_solvent_model} if self.spec.family == "gw-bse" else {}),
        }

    def settings(self) -> dict:
        """The tier's native knobs. The level of theory (`method_tier`), the absorption-max rule
        (`ABSORPTION_MAX_RULE`) and the geometry recipe (`GEOMETRY`) are reported in the record's `method_tier`,
        `provenance` and `geometry`, not here."""
        out = {
            "preset": self.preset,
            "method": self.method,
            "functional": self.functional,
            "basis": self.basis,
            "auxbasis": self.auxbasis,
            "n_roots": self.n_roots,
            "spin": "singlet",
            "n_conformers": self.n_conformers,
            "seed": self.seed,
            "window_nm": list(self.window_nm),
            "f_bright": self.f_bright,
            "solvent": self._solvent_record(),
            "delta_scf_transition": list(self.delta_scf_transition),
            "delta_scf_collapse_eV": self.delta_scf_collapse_eV,
        }
        if self.conformer_weighting != "uniform":
            out["conformer_weighting"] = self.conformer_weighting
            out["temperature_K"] = self.temperature_K
        if self.geometry_optimization != "none":
            out["geometry_optimization"] = self.geometry_optimization
        if self.band != "brightest":
            out["band"] = self.band
        if self.bse_solver != "dense":
            out["bse_solver"] = self.bse_solver
        return out

    def produces(self) -> dict[str, str]:
        """The quantities this method fills; the rest of `QUANTITIES` stay NaN (ΔSCF has no oscillator strength, so
        it produces `S1_eV` only)."""
        return {q: QUANTITIES[q] for q in self.spec.quantities}

    def systematic_floor(self, quantity: str) -> float | None:
        produced = self.produces()
        if quantity not in produced:
            raise KeyError(f"tier {self.name!r} does not produce {quantity!r}; produces {sorted(produced)}")
        calibrated = self.calibration()
        if calibrated is None:
            return None  # this calculation has not been compared against measured spectra: unmeasured, never guessed
        return calibrated.get(quantity)

    def calibration(self) -> dict[str, float] | None:
        """The measured floors (`{quantity: floor}`) that apply to exactly this calculation, or None
        (`CALIBRATED_FLOORS`)."""
        have = {
            "method": self.method,
            "functional": (self.functional or "").lower() or None,
            "basis": self.basis.lower(),
            "band": self.band,
            "f_bright": self.f_bright,
            "geometry_optimization": self.geometry_optimization,
            "conformer_weighting": self.conformer_weighting,
            "solvent_response": self.solvent_response,
            "solvated": self.solvent is not None,
        }
        for cond, floors in CALIBRATED_FLOORS:
            if self.n_roots >= cond["min_n_roots"] and all(have[k] == v for k, v in cond.items() if k != "min_n_roots"):
                return dict(floors)
        return None

    def estimate_cost(self, candidates: list[Candidate]) -> dict:
        work = (
            "three SCFs (ground, MOM-held mixed, triplet)"
            if self.spec.states == "state"
            else f"one SCF plus a {self.method} solve for {self.n_roots} roots"
        )
        if self.geometry_optimization != "none":
            work += " after a PBE/def2-SVP geometry optimization (minutes for a dye of 20 heavy atoms)"
        return {"quantity": "wall_time", "unit": "s", "predicted": None, "basis": f"unmeasured: {work} per conformer"}

    def run(self, candidates: list[Candidate], ctx: dict | None = None) -> None:
        import ferric

        bs = ferric.BasisSet.bundled(self.basis)
        aux = ferric.BasisSet.bundled(self.auxbasis) if self.auxbasis is not None else None
        for cand in candidates:
            energies: list[float] | None = None
            if not cand.poses:
                cand.poses, energies = conformers_with_energies(cand.smiles, self.n_conformers, self.seed)
            weights = self._conformer_weights(cand, energies)
            charge = _net_charge(cand.smiles)
            self.delta_scf.pop(cand.name, None)
            poses = list(cand.poses)
            self.optimized_poses.pop(cand.name, None)
            if self.geometry_optimization != "none":
                poses = [self._optimized(ferric, p, charge, f"{cand.name} pose {i}") for i, p in enumerate(poses)]
                self.optimized_poses[cand.name] = poses
            spectra = [
                self._one(ferric, pose, bs, aux, charge, f"{cand.name} pose {i}", cand.name)
                for i, pose in enumerate(poses)
            ]
            self.spectra[cand.name] = spectra
            self.weights.pop(cand.name, None)
            self.conformer_energies.pop(cand.name, None)
            if weights is not None:
                self.weights[cand.name] = weights
                self.conformer_energies[cand.name] = list(energies or [])
            if ctx is not None:
                ctx.setdefault("excited_states", {})[cand.name] = spectra
            rows = [absorption_max(s, self.window_nm, self.f_bright, self.band) for s in spectra]
            cand.per_pose["lambda_max_nm"] = [r[0] for r in rows]
            cand.per_pose["E_max_eV"] = [r[1] for r in rows]
            cand.per_pose["f_max"] = [r[2] for r in rows]
            cand.per_pose["S1_eV"] = [s.energies_eV[0] if s.energies_eV else math.nan for s in spectra]
            cand.per_pose["f_S1"] = [s.oscillator_strengths[0] if s.energies_eV else math.nan for s in spectra]

    def _conformer_weights(self, cand: Candidate, energies: list[float] | None) -> list[float] | None:
        """None for uniform weighting; else the Boltzmann weights of the conformers' MMFF94 energies. Refused, never
        quietly uniform, when the conformers have no MMFF energies: poses handed in by an upstream tier carry none, and
        a molecule MMFF has no parameters for has none."""
        if self.conformer_weighting == "uniform":
            return None
        if energies is None:
            raise ExcitedStateError(
                f"{cand.name}: conformer_weighting='mmff-boltzmann' needs MMFF94 energies, which come only with the "
                "conformers this tier embeds and only for a molecule MMFF has parameters for"
            )
        return boltzmann_weights(energies, self.temperature_K)

    def _optimized(self, ferric, pose: Pose, charge: int, label: str) -> Pose:
        if self.geometry_reuse is None:
            return self._optimize(ferric, pose, charge, label)
        return self.geometry_reuse(
            pose, charge, self.geometry_optimization, lambda: self._optimize(ferric, pose, charge, label)
        )

    def _optimize(self, ferric, pose: Pose, charge: int, label: str) -> Pose:
        """`pose` relaxed at PBE/def2-SVP in vacuum. Refused, never returned half-relaxed, when it does not converge."""
        excited_methods.ferric_feature(ferric, "run_optimize")
        mol = ferric.Molecule.from_xyz_string(pose.to_xyz(label), charge=charge)
        try:
            res = ferric.run_optimize(
                mol,
                "def2-svp",
                max_steps=OPTIMIZATION_MAX_STEPS,
                e_conv=OPTIMIZATION_E_CONV,
                method="scf",
                xc="pbe",
            )
        except Exception as exc:  # noqa: BLE001 - name the conformer it failed on
            raise ExcitedStateError(f"{label}: geometry optimization failed: {exc}") from exc
        if not res.converged:
            raise ExcitedStateError(
                f"{label}: the PBE/def2-SVP geometry optimization did not converge in {OPTIMIZATION_MAX_STEPS} steps"
            )
        lines = res.mol().to_xyz_string().strip().splitlines()[2:]
        symbols = tuple(ln.split()[0] for ln in lines)
        coords = np.array([[float(x) for x in ln.split()[1:4]] for ln in lines])
        return Pose(symbols, coords)

    def _one(self, ferric, pose: Pose, bs, aux, charge: int, label: str, cand_name: str | None = None) -> Spectrum:
        if self.method == "delta-scf":
            return self._delta_scf(ferric, pose, bs, charge, label, cand_name)
        mol = ferric.Molecule.from_xyz_string(pose.to_xyz(label), charge=charge)
        try:
            if self.method in ("bse-tda", "bse"):
                name = "run_bse_tda" if self.method == "bse-tda" else "run_bse_full"
                run = excited_methods.ferric_feature(ferric, name)
                res = run(mol, bs, aux, **self._bse_kwargs(ferric, name))
                e = np.asarray(res.omega, dtype=float)[: self.n_roots]
                f = np.asarray(res.oscillator_strength, dtype=float)[: self.n_roots]
            else:
                kw: dict = {}
                if self.spec.ferric_kernel:
                    excited_methods.ferric_feature(ferric, "run_tddft", "kernel")
                    kw["kernel"] = self.spec.ferric_kernel
                if self.solvent is not None:
                    kw.update(solvent=self.solvent, pcm_solvation=self.solvent_response)
                    if self.solvent_optical_epsilon is not None:
                        kw["pcm_eps_optical"] = self.solvent_optical_epsilon
                res = ferric.run_tddft(
                    mol, bs, aux, functional=self.functional, n_roots=self.n_roots, method=self.spec.ferric_method, **kw
                )
                e = np.asarray(res.excitation_energies, dtype=float)
                f = np.asarray(res.oscillator_strengths, dtype=float)
        except excited_methods.ExcitedMethodUnavailable:
            raise  # this ferric lacks a feature: say which, not that the calculation failed
        except Exception as exc:  # noqa: BLE001 - ferric raises a generic error; name the conformer it failed on
            raise ExcitedStateError(f"{label}: {self.method} failed: {exc}") from exc
        return Spectrum(tuple(float(x) * HARTREE_TO_EV for x in e), tuple(float(x) for x in f))

    def _bse_kwargs(self, ferric, name: str) -> dict:
        """`run_bse_tda` / `run_bse_full` keywords beyond the defaults, each checked against this ferric first, so
        an older build is refused by name (`ExcitedMethodUnavailable`) instead of computing the G0W0@HF vacuum case
        it can do. Nothing is passed for the defaults, so an rc14 ferric still runs every earlier BSE tier."""
        kw: dict = {}

        def need(keyword: str, value) -> None:
            excited_methods.ferric_feature(ferric, name, keyword)
            kw[keyword] = value

        if self.functional is not None:
            need("xc", self.functional)
        if self.bse_solver == "davidson":
            need("solver", "davidson")
            kw["n_roots"] = self.n_roots
        if self.solvent is not None:
            need("solvent", self.solvent)
            kw["pcm_solvation"] = self.solvent_response
            if self.solvent_optical_epsilon is not None:
                kw["pcm_eps_optical"] = self.solvent_optical_epsilon
            if self.bse_solvent_model != "response":
                need("pcm_state_specific", True)
            if self.bse_solvent_model == "state-specific-cohsex":
                need("pcm_full_self_energy", True)
        return kw

    def _delta_scf(self, ferric, pose: Pose, bs, charge: int, label: str, cand_name: str | None) -> Spectrum:
        """One conformer's ΔSCF S1 as a one-root spectrum with no oscillator strength (NaN)."""
        try:
            out = run_delta_scf(
                ferric,
                pose.to_xyz(label),
                charge,
                bs,
                self.functional,
                self.delta_scf_transition,
                self.delta_scf_collapse_eV,
            )
        except Exception as exc:  # noqa: BLE001 - name the conformer, keep the reason (collapse, no convergence)
            raise ExcitedStateError(f"{label}: delta-scf failed: {exc}") from exc
        s1_ev, t1_ev = out["S1"] * HARTREE_TO_EV, out["T1"] * HARTREE_TO_EV
        if cand_name is not None:
            self.delta_scf.setdefault(cand_name, []).append(
                {
                    "E0_Ha": out["E0"],
                    "E_mixed_Ha": out["E_mixed"],
                    "E_triplet_Ha": out["E_triplet"],
                    "S1_eV": s1_ev,
                    "T1_eV": t1_ev,
                }
            )
        return Spectrum((s1_ev,), (math.nan,))


def broadened_spectrum(
    spectra: list[Spectrum], nm_grid, fwhm_eV: float = 0.3, weights: list[float] | None = None
) -> np.ndarray:
    """The conformer-averaged absorption band on `nm_grid`: each root a Gaussian in ENERGY of full width `fwhm_eV`
    and area its oscillator strength, summed over roots, averaged over conformers, sampled at the energies of the
    wavelengths in `nm_grid`. Units: oscillator strength per eV. Roots with no oscillator strength (NaN, e.g. ΔSCF)
    contribute nothing. A reading of the stick spectra to lay over a measured band, not a vibronic band shape."""
    grid_e = HC_EV_NM / np.asarray(nm_grid, dtype=float)
    if fwhm_eV <= 0:
        raise ValueError("fwhm_eV must be positive")
    sigma = fwhm_eV / (2.0 * math.sqrt(2.0 * math.log(2.0)))
    norm = 1.0 / (sigma * math.sqrt(2.0 * math.pi))
    out = np.zeros_like(grid_e)
    if not spectra:
        return out
    if weights is not None and len(weights) != len(spectra):
        raise ValueError(f"{len(weights)} weights for {len(spectra)} conformers")
    w = [1.0 / len(spectra)] * len(spectra) if weights is None else [float(x) / sum(weights) for x in weights]
    for spec, wi in zip(spectra, w, strict=True):
        for e, f in zip(spec.energies_eV, spec.oscillator_strengths, strict=True):
            if math.isfinite(e) and math.isfinite(f) and e > 0:
                out += wi * f * norm * np.exp(-0.5 * ((grid_e - e) / sigma) ** 2)
    return out


def ferric_version() -> str | None:
    try:
        import ferric

        return getattr(ferric, "__version__", None)
    except ImportError:
        return None
