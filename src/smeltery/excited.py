"""Excited states: a tier that wraps ferric's linear-response solvers (`run_tddft`, `run_bse_tda`).

The near-term use is the absorption of dyes and dark quenchers (BHQ-type azo chromophores), checked against a
collaborator's measured absorption maxima. The tier computes, per candidate and per conformer, the lowest
`n_roots` singlet excitations and their length-gauge oscillator strengths, and reduces each conformer's spectrum to
a few scalars the rest of smeltery (and a model) can use:

* `lambda_max_nm` -- the absorption maximum, read as the BRIGHTEST root whose wavelength lies in `window_nm`
  (`absorption_max`); NaN when no root in the window has `f >= f_bright`. This is a stick-spectrum reading, not a
  broadened band maximum: the rule is recorded with the value (`ABSORPTION_MAX_RULE`).
* `E_max_eV`, `f_max` -- that root's energy and oscillator strength.
* `S1_eV`, `f_S1` -- the lowest root, bright or not (a dark S1 below a bright S2 is common in azo dyes).

Every conformer is one `per_pose` sample, so a candidate's value is a conformer MEAN with its SEM -- the per-point
noise the proposer's Gaussian process reads. That SEM is conformer spread only: it says nothing about the method's
systematic error, which is why `systematic_floor` is None (unmeasured) until the tier is compared against measured
spectra. Conformers are ETKDG + MMFF in vacuum, unweighted: no Boltzmann weighting, no geometry
optimisation at the excited-state method's own level. Each of those moves an azo dye's band by tens of nm; they are
the known limits of this tier, not hidden ones.

Solvent is opt-in: `solvent=` (a ferric solvent name or a dielectric constant) solvates the reference and adds the
IEF-PCM linear response of the solvent to the excitation (`solvent_response="nonequilibrium"`, the default, at the
optical dielectric; `"equilibrium"` at the static one; ferric's `run_tddft(solvent=, pcm_solvation=,
pcm_eps_optical=)`). Geometries stay the vacuum conformers, there is no state-specific relaxation, and `bse-tda` has
no solvent. A solvated and a vacuum label are different tiers: the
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

import numpy as np

from .model import Candidate, Pose

#: eV * nm for a photon (hc), so lambda[nm] = HC_EV_NM / E[eV].
HC_EV_NM = 1239.841984
HARTREE_TO_EV = 27.211386245988
ABSORPTION_MAX_RULE = "brightest root with wavelength in window_nm and f >= f_bright (stick spectrum, no broadening)"
#: How the conformers a spectrum is averaged over are made; recorded with every result.
GEOMETRY = (
    "ETKDGv3 + MMFF94 in vacuum, heavy-atom RMS prune 0.5 A, unweighted conformer mean; "
    "unspecified acyclic double bonds (azo N=N, C=C, C=N) set to E"
)

#: Per-pose quantities the tier writes, and their units.
QUANTITIES: dict[str, str] = {
    "lambda_max_nm": "nm",
    "E_max_eV": "eV",
    "f_max": "dimensionless",
    "S1_eV": "eV",
    "f_S1": "dimensionless",
}

#: Methods the tier can run. "tda"/"casida" go to `ferric.run_tddft` (CIS/TDHF with functional=None);
#: "bse-tda" goes to `ferric.run_bse_tda` (G0W0 quasiparticles on an RHF reference, closed shell only).
METHODS = ("tda", "casida", "bse-tda")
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
    spec: Spectrum, window_nm: tuple[float, float] = (250.0, 1000.0), f_bright: float = 0.01
) -> tuple[float, float, float]:
    """`(lambda_nm, E_eV, f)` of the brightest root inside `window_nm` with `f >= f_bright`; NaNs when there is none."""
    lo, hi = window_nm
    best = None
    for e, f in zip(spec.energies_eV, spec.oscillator_strengths, strict=True):
        if e <= 0 or not math.isfinite(e):
            continue
        lam = HC_EV_NM / e
        if lo <= lam <= hi and f >= f_bright and (best is None or f > best[2]):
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
    try:
        AllChem.MMFFOptimizeMoleculeConfs(mol, maxIters=2000)
    except Exception:  # noqa: BLE001 - no MMFF parameters: the ETKDG geometry is kept, as structure.from_smiles does
        pass
    symbols = tuple(a.GetSymbol() for a in mol.GetAtoms())
    return [Pose(symbols, np.asarray(mol.GetConformer(i).GetPositions(), dtype=float)) for i in ids]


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
    #: Implicit solvent for `tda`/`casida`: a ferric solvent name or a dielectric constant (None = vacuum).
    solvent: str | float | None = None
    #: "nonequilibrium" (optical epsilon, vertical absorption), "equilibrium" (static).
    solvent_response: str = "nonequilibrium"
    #: n^2 of a solvent given as a number (named solvents use ferric's table).
    solvent_optical_epsilon: float | None = None
    #: `{candidate name: [Spectrum per pose]}`, filled by `run`.
    spectra: dict[str, list[Spectrum]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.preset is not None and self.preset not in PRESETS:
            raise ValueError(f"unknown preset {self.preset!r}; known: {sorted(PRESETS)}")
        base = dict(PRESETS[self.preset]) if self.preset is not None else {}
        self.method = self.method or base.get("method") or "tda"
        if self.functional is None:
            self.functional = base.get("functional")
        self.basis = self.basis or base.get("basis") or "def2-svp"
        self.auxbasis = self.auxbasis or base.get("auxbasis") or "def2-universal-jkfit"
        if self.method not in METHODS:
            raise ValueError(f"method must be one of {METHODS}, got {self.method!r}")
        if self.method == "bse-tda" and self.functional is not None:
            raise ValueError("bse-tda runs on an RHF reference; it takes no functional")
        if self.n_roots < 1 or self.n_conformers < 1:
            raise ValueError("n_roots and n_conformers must be positive")
        if self.solvent is None:
            if self.solvent_optical_epsilon is not None or self.solvent_response != "nonequilibrium":
                raise ValueError("solvent_response / solvent_optical_epsilon need solvent=")
        elif self.method == "bse-tda":
            raise ValueError("bse-tda has no implicit-solvent response; use method tda or casida")
        elif self.solvent_response not in SOLVENT_RESPONSES:
            raise ValueError(f"solvent_response must be one of {SOLVENT_RESPONSES}, got {self.solvent_response!r}")

    # ---- the Tier protocol ----------------------------------------------------------------------------------

    def method_tier(self) -> dict:
        """The level of theory a label was computed at: what a record carries so labels from different tiers are
        never pooled by accident. `id` is a stable short key (`<method>[-<functional>]/<basis>`)."""
        fn = self.functional.lower() if self.functional else ("hf" if self.method != "bse-tda" else "g0w0@hf")
        solv = "" if self.solvent is None else f"+{self._solvent_tag()}"
        return {
            "id": f"{self.method}-{fn}/{self.basis.lower()}{solv}",
            "preset": self.preset,
            "method": self.method,
            "functional": self.functional,
            "basis": self.basis,
            "auxbasis": self.auxbasis,
            "n_roots": self.n_roots,
            "spin": "singlet",
            "solvent": self._solvent_record(),
        }

    def _solvent_tag(self) -> str:
        return f"pcm[{str(self.solvent).lower()},{self.solvent_response}]"

    def _solvent_record(self) -> dict | None:
        if self.solvent is None:
            return None
        return {
            "model": "IEF-PCM",
            "solvent": self.solvent,
            "response": self.solvent_response,
            "optical_epsilon": self.solvent_optical_epsilon,
        }

    def settings(self) -> dict:
        """The tier's native knobs. The level of theory (`method_tier`), the absorption-max rule
        (`ABSORPTION_MAX_RULE`) and the geometry recipe (`GEOMETRY`) are reported in the record's `method_tier`,
        `provenance` and `geometry`, not here."""
        return {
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
        }

    def produces(self) -> dict[str, str]:
        return dict(QUANTITIES)

    def systematic_floor(self, quantity: str) -> float | None:
        if quantity not in QUANTITIES:
            raise KeyError(f"tier {self.name!r} does not produce {quantity!r}; produces {sorted(QUANTITIES)}")
        return None  # not yet compared against measured spectra: unmeasured, never guessed

    def estimate_cost(self, candidates: list[Candidate]) -> dict:
        return {
            "quantity": "wall_time",
            "unit": "s",
            "predicted": None,
            "basis": f"unmeasured: one SCF plus a {self.method} solve for {self.n_roots} roots per conformer",
        }

    def run(self, candidates: list[Candidate], ctx: dict | None = None) -> None:
        import ferric

        bs = ferric.BasisSet.bundled(self.basis)
        aux = ferric.BasisSet.bundled(self.auxbasis)
        for cand in candidates:
            if not cand.poses:
                cand.poses = conformers(cand.smiles, self.n_conformers, self.seed)
            charge = _net_charge(cand.smiles)
            spectra = [
                self._one(ferric, pose, bs, aux, charge, f"{cand.name} pose {i}") for i, pose in enumerate(cand.poses)
            ]
            self.spectra[cand.name] = spectra
            if ctx is not None:
                ctx.setdefault("excited_states", {})[cand.name] = spectra
            rows = [absorption_max(s, self.window_nm, self.f_bright) for s in spectra]
            cand.per_pose["lambda_max_nm"] = [r[0] for r in rows]
            cand.per_pose["E_max_eV"] = [r[1] for r in rows]
            cand.per_pose["f_max"] = [r[2] for r in rows]
            cand.per_pose["S1_eV"] = [s.energies_eV[0] if s.energies_eV else math.nan for s in spectra]
            cand.per_pose["f_S1"] = [s.oscillator_strengths[0] if s.energies_eV else math.nan for s in spectra]

    def _one(self, ferric, pose: Pose, bs, aux, charge: int, label: str) -> Spectrum:
        mol = ferric.Molecule.from_xyz_string(pose.to_xyz(label), charge=charge)
        try:
            if self.method == "bse-tda":
                res = ferric.run_bse_tda(mol, bs, aux)
                e = np.asarray(res.omega, dtype=float)[: self.n_roots]
                f = np.asarray(res.oscillator_strength, dtype=float)[: self.n_roots]
            else:
                kw: dict = {}
                if self.solvent is not None:
                    kw = {"solvent": self.solvent, "pcm_solvation": self.solvent_response}
                    if self.solvent_optical_epsilon is not None:
                        kw["pcm_eps_optical"] = self.solvent_optical_epsilon
                res = ferric.run_tddft(
                    mol, bs, aux, functional=self.functional, n_roots=self.n_roots, method=self.method, **kw
                )
                e = np.asarray(res.excitation_energies, dtype=float)
                f = np.asarray(res.oscillator_strengths, dtype=float)
        except Exception as exc:  # noqa: BLE001 - ferric raises a generic error; name the conformer it failed on
            raise ExcitedStateError(f"{label}: {self.method} failed: {exc}") from exc
        return Spectrum(tuple(float(x) * HARTREE_TO_EV for x in e), tuple(float(x) for x in f))


def ferric_version() -> str | None:
    try:
        import ferric

        return getattr(ferric, "__version__", None)
    except ImportError:
        return None
