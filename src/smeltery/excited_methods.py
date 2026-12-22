"""The excited-state methods `ExcitedStates` dispatches to, and which of them ferric backs today.

One row (`ExcitedMethod`) per method name a tier accepts, grouped into the five families a chemist asks for:
TDDFT, RPA, CIS, GW-BSE and ΔSCF. A row says which ferric call backs it, whether it takes a functional, whether it
returns the lowest `n_roots` roots or one targeted state, whether it gives oscillator strengths and implicit solvent,
and the per-pose quantities it produces. A row ferric cannot back yet is still listed, with `implemented=False` and
the reason; asking for it raises `ExcitedMethodUnavailable` instead of returning nothing or falling back to another
method. See docs/superpowers/specs/2026-12-07-excited-state-methods-design.md.

ΔSCF is the one method built here rather than in ferric: the start densities and the Ziegler spin purification are
pure numpy (`delta_scf_start_densities`, `delta_scf_excitations`), and `run_delta_scf` drives ferric's RHF/RKS and
UHF/UKS solvers with MOM against the starting orbitals. No RDKit, and ferric only inside `run_delta_scf`.
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass

import numpy as np

HARTREE_TO_EV = 27.211386245988

#: The method families, in the order the user named them.
FAMILIES = ("tddft", "rpa", "cis", "gw-bse", "delta-scf")

#: Every per-pose quantity an excited-state tier can write (the full set a roots method with oscillator strengths
#: produces); `ExcitedMethod.quantities` is the subset one method fills.
ALL_QUANTITIES = ("lambda_max_nm", "E_max_eV", "f_max", "S1_eV", "f_S1")

FUNCTIONAL_RULES = ("optional", "forbidden", "required")


class ExcitedMethodUnavailable(ValueError):
    """The method is known but nothing backs it yet; the message says why."""


class DeltaScfError(RuntimeError):
    """A ΔSCF state could not be reached: an SCF did not converge, or the excited state collapsed to the ground."""


@dataclass(frozen=True)
class ExcitedMethod:
    """One method an excited-state tier can be asked for. See the module docstring."""

    name: str
    family: str
    implemented: bool
    summary: str
    #: The ferric call behind it, as text (None when unimplemented).
    ferric_call: str | None = None
    #: `run_tddft`'s own `method=` for the linear-response rows; None otherwise.
    ferric_method: str | None = None
    #: `run_tddft`'s `kernel=` when the row is not the reference's own response ("hartree" for the direct RPA).
    ferric_kernel: str | None = None
    functional: str = "optional"
    #: "roots": the lowest n_roots; "state": one targeted state per conformer.
    states: str = "roots"
    oscillator_strengths: bool = True
    solvent: bool = False
    quantities: tuple[str, ...] = ALL_QUANTITIES
    why_unimplemented: str | None = None

    def __post_init__(self) -> None:
        if self.family not in FAMILIES:
            raise ValueError(f"{self.name}: family must be one of {FAMILIES}, got {self.family!r}")
        if self.functional not in FUNCTIONAL_RULES:
            raise ValueError(f"{self.name}: functional rule must be one of {FUNCTIONAL_RULES}")
        if self.implemented == (self.why_unimplemented is not None):
            raise ValueError(f"{self.name}: an unimplemented method needs a reason, an implemented one none")
        unknown = set(self.quantities) - set(ALL_QUANTITIES)
        if unknown:
            raise ValueError(f"{self.name}: unknown quantities {sorted(unknown)}")

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "family": self.family,
            "implemented": self.implemented,
            "summary": self.summary,
            "ferric_call": self.ferric_call,
            "functional": self.functional,
            "states": self.states,
            "oscillator_strengths": self.oscillator_strengths,
            "solvent": self.solvent,
            "quantities": list(self.quantities),
            "why_unimplemented": self.why_unimplemented,
        }


_TABLE: tuple[ExcitedMethod, ...] = (
    ExcitedMethod(
        "tda",
        "tddft",
        True,
        "Tamm-Dancoff linear response (TDA-TDDFT with a functional, CIS without one)",
        ferric_call='run_tddft(method="tda")',
        ferric_method="tda",
        solvent=True,
    ),
    ExcitedMethod(
        "casida",
        "tddft",
        True,
        "full (A, B) linear response (Casida TDDFT with a functional, TDHF without one)",
        ferric_call='run_tddft(method="casida")',
        ferric_method="casida",
        solvent=True,
    ),
    ExcitedMethod(
        "cis",
        "cis",
        True,
        "configuration interaction singles on an RHF reference (the TDA of TDHF)",
        ferric_call='run_tddft(method="tda", functional=None)',
        ferric_method="tda",
        functional="forbidden",
        solvent=True,
    ),
    ExcitedMethod(
        "rpa",
        "rpa",
        True,
        "RPA in the quantum-chemistry sense: full (A, B) response on an RHF reference, i.e. TDHF",
        ferric_call='run_tddft(method="casida", functional=None)',
        ferric_method="casida",
        functional="forbidden",
        solvent=True,
    ),
    ExcitedMethod(
        "drpa",
        "rpa",
        True,
        "direct RPA (TD-Hartree): Coulomb-only response, the polarizability under GW's screened interaction",
        ferric_call='run_tddft(method="casida", kernel="hartree")',
        ferric_method="casida",
        ferric_kernel="hartree",
        functional="forbidden",
    ),
    ExcitedMethod(
        "bse-tda",
        "gw-bse",
        True,
        "Bethe-Salpeter equation in the Tamm-Dancoff approximation on G0W0 quasiparticles (closed shell); on an "
        "RHF reference, or on a Kohn-Sham one when a functional is given (G0W0@KS, ferric >= 0.1.0rc15)",
        ferric_call="run_bse_tda",
        solvent=True,
    ),
    ExcitedMethod(
        "bse",
        "gw-bse",
        True,
        "full Bethe-Salpeter equation (with the B block) on G0W0 quasiparticles (closed shell); RHF or, with a "
        "functional, Kohn-Sham reference (ferric >= 0.1.0rc15)",
        ferric_call="run_bse_full",
        solvent=True,
    ),
    ExcitedMethod(
        "delta-scf",
        "delta-scf",
        True,
        "ΔSCF: a MOM-held HOMO->LUMO determinant, spin-purified (Ziegler 2E_mix - E_T) against the ground state",
        ferric_call="run_rhf/run_dft, then run_uhf/run_uks(dm0=, mom_reference='initial')",
        states="state",
        oscillator_strengths=False,
        quantities=("S1_eV",),
    ),
)

#: Every method name the tier knows, implemented or not.
METHODS: dict[str, ExcitedMethod] = {m.name: m for m in _TABLE}


def implemented_methods() -> tuple[str, ...]:
    """The names a tier can run, in table order."""
    return tuple(m.name for m in _TABLE if m.implemented)


def by_family(family: str) -> tuple[ExcitedMethod, ...]:
    """Every row of one family, implemented or not."""
    if family not in FAMILIES:
        raise ValueError(f"family must be one of {FAMILIES}, got {family!r}")
    return tuple(m for m in _TABLE if m.family == family)


def resolve(name: str) -> ExcitedMethod:
    """The row for `name`. Unknown is a ValueError listing the known names; known but unimplemented raises
    `ExcitedMethodUnavailable` with the reason."""
    m = METHODS.get(name)
    if m is None:
        raise ValueError(f"method must be one of the known methods {sorted(METHODS)}, got {name!r}")
    if not m.implemented:
        raise ExcitedMethodUnavailable(f"excited-state method {name!r} is not implemented: {m.why_unimplemented}")
    return m


# ---- ΔSCF -------------------------------------------------------------------------------------------------------


def occupied_density(c: np.ndarray, occupied: list[int]) -> np.ndarray:
    """The one-spin AO density C[:, occ] C[:, occ]^T."""
    co = np.asarray(c, dtype=float)[:, occupied]
    return co @ co.T


def delta_scf_start_densities(
    c: np.ndarray, nocc: int, transition: tuple[int, int] = (0, 0)
) -> dict[str, tuple[np.ndarray, np.ndarray]]:
    """Start densities `(D_alpha, D_beta)` for the ΔSCF mixed and triplet determinants of the promotion
    HOMO-h -> LUMO+p, `transition=(h, p)`, from closed-shell orbitals `c` (columns ascending in energy) with `nocc`
    doubly occupied.

    `"mixed"` (Ms = 0): alpha keeps the ground occupation, beta has the hole orbital swapped for the particle one.
    `"triplet"` (Ms = 1): alpha gains the particle orbital, beta loses the hole one."""
    c = np.asarray(c, dtype=float)
    h, p = (int(x) for x in transition)
    nmo = c.shape[1]
    hole, particle = nocc - 1 - h, nocc + p
    if nocc < 1 or h < 0 or p < 0 or hole < 0 or particle >= nmo:
        raise ValueError(f"transition HOMO-{h} -> LUMO+{p} is outside {nocc} occupied of {nmo} orbitals")
    occ = list(range(nocc))
    excited = [i for i in occ if i != hole] + [particle]
    return {
        "mixed": (occupied_density(c, occ), occupied_density(c, excited)),
        "triplet": (occupied_density(c, [*occ, particle]), occupied_density(c, [i for i in occ if i != hole])),
    }


def ziegler_singlet(e_mixed: float, e_triplet: float) -> float:
    """The open-shell singlet energy from the Ms = 0 mixed determinant and the Ms = 1 triplet: 2 E_mix - E_T."""
    return 2.0 * float(e_mixed) - float(e_triplet)


def delta_scf_excitations(
    e_ground: float, e_mixed: float, e_triplet: float, collapse_eV: float = 0.05
) -> tuple[float, float]:
    """`(S1, T1)` in Hartree. Raises `DeltaScfError` when the mixed state lies within `collapse_eV` of the ground
    state: MOM lost the promotion and the SCF fell back to the aufbau determinant."""
    if (float(e_mixed) - float(e_ground)) * HARTREE_TO_EV < collapse_eV:
        raise DeltaScfError(
            f"the excited determinant collapsed to the ground state (E_mix - E0 = "
            f"{(float(e_mixed) - float(e_ground)) * HARTREE_TO_EV:.4f} eV < {collapse_eV} eV)"
        )
    return ziegler_singlet(e_mixed, e_triplet) - float(e_ground), float(e_triplet) - float(e_ground)


def ferric_feature(ferric, name: str, keyword: str | None = None):
    """`ferric.<name>`, refused (`ExcitedMethodUnavailable`) unless this ferric has it and, when `keyword` is given,
    takes it as an argument. The published ferric lags the development one, so `drpa` (`run_tddft(kernel=)`) and
    `bse` (`run_bse_full`) check the build they were handed instead of failing inside a calculation."""
    version = getattr(ferric, "__version__", "unknown")
    fn = getattr(ferric, name, None)
    if fn is None:
        raise ExcitedMethodUnavailable(f"ferric {version} has no {name}; install a ferric that does")
    if keyword is not None:
        try:
            params = inspect.signature(fn).parameters
        except (TypeError, ValueError):
            return fn
        takes = keyword in params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
        if not takes:
            raise ExcitedMethodUnavailable(f"ferric {version}'s {name} takes no {keyword}=; install a ferric that does")
    return fn


def _converged(res, what: str) -> None:
    if not bool(getattr(res, "converged", True)):
        raise DeltaScfError(f"the {what} SCF did not converge")


def _open_shell_solver(ferric, name: str):
    """`ferric.<name>`, refused unless it takes the `dm0` start density and `mom_reference` that ΔSCF needs.

    ferric 0.1.0rc10 (uv.lock's pin) has neither keyword and no `run_uks`; 0.1.0rc12 has both on `run_uhf` but
    `run_uks` lacks `mom_reference`. Checked before the ground-state SCF, so a ferric without them fails at once."""
    version = getattr(ferric, "__version__", "unknown")
    fn = getattr(ferric, name, None)
    if fn is None:
        raise DeltaScfError(f"ΔSCF needs ferric.{name}, which ferric {version} does not have")
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return fn
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return fn
    missing = [k for k in ("dm0", "mom_reference") if k not in params]
    if missing:
        raise DeltaScfError(f"ΔSCF needs ferric.{name} to take {' and '.join(missing)}; ferric {version} does not")
    return fn


def run_delta_scf(
    ferric,
    xyz: str,
    charge: int,
    basis,
    functional: str | None,
    transition: tuple[int, int] = (0, 0),
    collapse_eV: float = 0.05,
) -> dict:
    """ΔSCF for one geometry. Returns `{E0, E_mixed, E_triplet, S1, T1}` in Hartree.

    Ground: `run_rhf` (functional None) or `run_dft`. Mixed (multiplicity 1) and triplet (multiplicity 3):
    `run_uhf` / `run_uks` from `delta_scf_start_densities`, with `mom_reference="initial"` so MOM holds the starting
    occupation from the first iteration."""
    solve = _open_shell_solver(ferric, "run_uhf" if functional is None else "run_uks")
    mol = ferric.Molecule.from_xyz_string(xyz, charge=charge)
    nelec = int(ferric.AoIntegrals(mol, basis).nelec)
    if nelec % 2:
        raise DeltaScfError(f"ΔSCF here needs a closed-shell ground state; {nelec} electrons")
    ground = ferric.run_rhf(mol, basis) if functional is None else ferric.run_dft(mol, basis, functional=functional)
    _converged(ground, "ground-state")
    starts = delta_scf_start_densities(np.asarray(ground.mo_coefficients()), nelec // 2, transition)

    def open_shell(m, dm0):
        if functional is None:
            return solve(m, basis, dm0=dm0, mom_reference="initial")
        return solve(m, basis, functional=functional, dm0=dm0, mom_reference="initial")

    mixed = open_shell(mol, starts["mixed"])
    _converged(mixed, "mixed-state")
    triplet = open_shell(ferric.Molecule.from_xyz_string(xyz, charge=charge, multiplicity=3), starts["triplet"])
    _converged(triplet, "triplet")
    e0, em, et = float(ground.energy), float(mixed.energy), float(triplet.energy)
    s1, t1 = delta_scf_excitations(e0, em, et, collapse_eV)
    return {"E0": e0, "E_mixed": em, "E_triplet": et, "S1": s1, "T1": t1}
