"""Cost model for the DFT tier — what actually drives its size.

PORTED from ferric's `tools/pipeline/cost.py` at commit 8637a5d (the commit
pinned in pyproject.toml). The DFT section below is that file's logic and
constants unchanged; every constant keeps the ferric source file it was read
from. The RHF section at the end is smeltery's own: the FieldInteraction tier
is RHF, which has no XC grid, so the DFT terms do not apply to it.

Quote any cost SHARE with its basis. The campaign split is 72.7% docking at
STO-3G but 39.8% docking / 60.0% DFT at the def2-svp default; a share without
its basis is not a number.

This module exists because of a REASONING error, not a coding one. The
campaign record twice claimed tier 4's blowup "is not a size effect" on the
grounds that a 234-basis-function job outran a 330-function one. That
comparison is void: in ferric, KS-DFT's grid is a flat 75x110 Becke-Lebedev
grid **per atom** (`crates/ferric-dft/src/grid.rs`), so the exchange-correlation
cost scales with ATOM COUNT and is independent of the basis set.

The practical consequence is counter-intuitive enough to be worth encoding:
**shrinking the basis can INCREASE resident memory**, because the AO cache is
`4 * nbf * npts * 8` bytes and `npts` is fixed by the geometry. Going from a
32-atom alkane at def2-SVP to a 70-atom drug at STO-3G cuts nbf by 0.71x but
raises npts by 2.19x, for a net 1.55x -- a bigger cache from a smaller basis.

Numbers here are structural (grid dimensions read from the Rust source), not
timings, so they carry no machine dependence.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from functools import lru_cache
from importlib import resources

# Source: ferric crates/ferric-dft/src/grid.rs, AtomicGridConfig default: the "fine" production grid.
N_RADIAL = 75
N_ANGULAR = 110
GRID_POINTS_PER_ATOM = N_RADIAL * N_ANGULAR

# Source: ferric crates/ferric-dft/src/ks.rs: chi + dchi = AoGridKind::ValueAndGrad.planes() == 4 planes of f64.
AO_CACHE_PLANES = 4
BYTES_PER_F64 = 8


@dataclass(frozen=True)
class DftSize:
    """The two axes that set a KS-DFT job's cost, kept separate on purpose."""

    n_atoms: int
    n_basis_functions: int

    @property
    def grid_points(self) -> int:
        """Total XC grid points. Depends ONLY on atom count."""
        return self.n_atoms * GRID_POINTS_PER_ATOM

    @property
    def ao_cache_bytes(self) -> int:
        """Resident chi + grad-chi cache: 4 * nbf * npts * 8."""
        return AO_CACHE_PLANES * self.n_basis_functions * self.grid_points * BYTES_PER_F64

    @property
    def ao_cache_gb(self) -> float:
        return self.ao_cache_bytes / 1e9

    @property
    def xc_work(self) -> int:
        """nbf x npts -- the size of one pass over the grid."""
        return self.n_basis_functions * self.grid_points

    @property
    def xc_fock_work(self) -> int:
        """nbf^2 x npts -- the XC Fock assembly, done EVERY SCF iteration.

        This is the term that actually sets KS-DFT wall time at drug scale.
        `vxc.rs` assembles V_xc with `buf.dot(&chi.t())`, an (nbf, npts) x
        (npts, nbf) GEMM. Since npts is proportional to atom count, this is
        cubic in molecular size -- and it is paid per iteration, not once.

        Calibrated against measured alkane runs (STO-3G/PBE, 10 iterations
        each), predicting from alkane_5 alone:

            atoms   predicted   actual
               32       17.8 s   19.6 s
               62      134.3 s  130.2 s

        Within 10% across a 54x span of cost.

        **This term is PER ITERATION; the iteration count is a separate
        factor and it is NOT constant across chemistries.** Every alkane
        converged in exactly 10 iterations, but danuglipron took **18**
        (measured 2026-09-02, 612.4 s, converged, on a verified-quiet box).
        So predicting a wall time needs BOTH factors:

            wall ~ xc_fock_work x (seconds per iteration) x (iterations)

        Scaling alkane_20's 130.2 s by work alone predicts 6.8 min and the
        actual is 10.2 min (1.50x). Multiply through by the real iteration
        ratio (18/10) instead and the per-iteration model lands within 20%,
        slightly conservative.

        `predicted_seconds` assumes a COMPARABLE iteration count and is
        therefore a LOWER BOUND for a molecule that converges more slowly than
        the reference. Do not quote it as a promised wall time; use
        `PyDftResult.iterations` from a real run to calibrate a new chemistry.
        """
        return (self.n_basis_functions**2) * self.grid_points

    def predicted_seconds(self, reference: "DftSize", reference_seconds: float) -> float:
        """Scale a measured runtime from `reference` to this system.

        Uses `xc_fock_work`, NOT atom count and NOT nbf alone -- both of those
        mispredict badly (see the module docstring). Assumes a comparable
        iteration count, which held at exactly 10 across 17-62 atoms.
        """
        if reference.xc_fock_work == 0:
            raise ValueError("reference system has zero XC work")
        return reference_seconds * self.xc_fock_work / reference.xc_fock_work


# STO-3G contracted functions per atom, by row. Enough to compare two
# molecules' XC work without building a basis; NOT a general basis-set model.
# Each entry is ferric's own count (`ferric.shell_info` on `BasisSet.bundled("sto-3g")`;
# tests/test_cost.py checks them): row 1 is 1s, row 2 adds 2s 2p (5), row 3 adds 3s 3p (9).
# ferric's bundled STO-3G reaches Xe (verified on ferric 81f411c; an earlier build stopped at Ar, which is why
# Br and I were once absent), so row 4 adds 4s 3d 4p (18) and row 5 adds 5s 4d 5p (27). An element ferric's parser
# does not know (Cs and beyond) stays out, so the estimators say "cannot say" rather than guess.
_STO3G_NBF = {
    "H": 1,
    "He": 1,
    "C": 5,
    "N": 5,
    "O": 5,
    "F": 5,
    "B": 5,
    "Be": 5,
    "Li": 5,
    "Ne": 5,
    "Na": 9,
    "Mg": 9,
    "Al": 9,
    "Si": 9,
    "P": 9,
    "S": 9,
    "Cl": 9,
    "Ar": 9,
    "K": 13,
    "Ca": 13,
    "Se": 18,
    "Br": 18,
    "Kr": 18,
    "I": 27,
    "Xe": 27,
}
STO3G_NBF = _STO3G_NBF  # the public name; which elements the STO-3G estimators can count


def sto3g_basis_functions(symbols: list[str]) -> int:
    """Rough nbf for a symbol list at STO-3G. Unknown elements count as 5.

    Exists so two candidates can be compared on XC work (nbf x npts) rather
    than on atom count, which hides composition. An alkane is hydrogen-padded
    (1 function per H) while a drug is heavy-atom rich (5 per C/N/O/F), so
    two molecules with the SAME atom count can differ ~2x in XC work.
    """
    return sum(_STO3G_NBF.get(s, 5) for s in symbols)


def ri_tensor_gb(n_basis_functions: int, n_aux_functions: int, *, packed: bool = True) -> float:
    """Resident RI three-index `(P|mn)` tensor, in GB.

    `packed=True` (the default) is what ferric actually allocates: the `mn`
    pair index is SYMMETRIC, so it stores the triangle,
    `naux x nbf(nbf+1)/2 x 8` bytes. `packed=False` gives the dense
    `naux x nbf^2 x 8` form.

    **The dense form was this function's original return value and it
    overestimates by 2nbf/(nbf+1), i.e. ~2x at any real size.** Verified
    against ferric's own spill warning
    on a 74-atom ligand from the gen-compare set at def2-SVP (nbf=757,
    naux=3805, def2-universal-jkfit): ferric reported **8.73 GB**; the packed
    formula gives 8.73 GB (ratio 1.00) and the dense one 17.44 GB (ratio
    2.00). Nothing called this function, so no past number needed revising.

    `run_dft` always enables RI-J with `def2-universal-jkfit`. Measured on
    danuglipron that is **3,635 aux functions against 235 orbital functions
    (15x)**, for a 1.61 GB tensor (dense) -- a sixth of the run's ~9.75 GB peak.

    Counted from `crates/ferric-core/src/basis/bundled/def2-universal-jkfit.json`,
    not estimated: a first guess of "naux ~700-950" was low by ~4x and left
    1.2 GB wrongly filed as unexplained.

    **Do not read this as "switch to a smaller aux basis".** I wrote that
    first and it is not actionable: def2-universal-jkfit is already the
    SMALLEST JK-fitting set ferric bundles (75 aux functions per carbon, vs 79
    for cc-pVTZ-JKFIT and 106 for cc-pVQZ-JKFIT). The 15x ratio comes from
    STO-3G being tiny, not from the aux basis being unusually large, and
    fixing it would mean ADDING a small-basis JK set, not selecting one. The
    number is here so the term is accounted for, not as a tuning knob.
    """
    pairs = n_basis_functions * (n_basis_functions + 1) / 2 if packed else n_basis_functions**2
    return n_aux_functions * pairs * 8 / 1e9


def fits_in_budget(size: DftSize, budget_gb: float) -> bool:
    """Whether the full AO cache fits, i.e. whether ferric avoids batching.

    ks.rs falls back to walking the grid in point-batches (recomputing AO
    values per batch) when the cache exceeds the resolved budget. That is a
    performance cliff, so a caller that cares about wall time should check.
    """
    return size.ao_cache_gb <= budget_gb


# ---------------------------------------------------------------------------
# RHF tier (smeltery's own; not ported). Measured, not structural.
# ---------------------------------------------------------------------------
#
# FieldInteraction runs ferric RHF, which has no XC grid, so `xc_fock_work`
# says nothing about it. Its cost here is a measured reference time scaled by
# nbf**p, where p is FIT (log-log least squares on seconds per SCF iteration)
# to the `calibration` samples in data/cost_measurements.json. The `validation`
# samples are never used in the fit. Regenerate with scripts/measure_cost.py.
#
# Limits, stated so the number is not over-read:
# * it is for SINGLE-THREADED ferric (RAYON_NUM_THREADS=1); ferric's default
#   threading makes wall time depend on free cores, so it is not modelled;
# * it assumes the target converges in the reference's iteration count; SCF
#   iteration counts varied widely (vacuum + field) across the five samples,
#   the same caveat ferric's docstring above makes for DFT;
# * it is valid only for the measured basis, on the measured machine; any
#   other basis, or an element outside the STO-3G table, gets None.

DATA_FILE = "cost_measurements.json"


@dataclass(frozen=True)
class RhfCalibration:
    basis: str
    reference_name: str
    reference_nbf: int
    reference_seconds: float
    exponent: float  # fit on calibration seconds-per-iteration vs nbf
    machine: str
    ceiling_nbf: int = 0  # the largest nbf fitted; past it the prediction is an extrapolation
    reference_iterations: int = 0

    def predicted_seconds_per_pose(self, n_basis_functions: int) -> float:
        """Vacuum + field RHF wall seconds for one pose, assuming the reference's iteration count."""
        return self.reference_seconds * (n_basis_functions / self.reference_nbf) ** self.exponent

    def extrapolation_note(self, max_nbf: int) -> str:
        """Why this prediction is a LOWER BOUND, or "" when every pose is inside what was fitted.

        Two things make it low above the ceiling: the exponent is fitted below it, and the iteration count is the
        reference's. Measured: danuglipron at 235 bf took 79 iterations against benzoic acid's 36 and 1609 s against
        the fit's 934, i.e. 1.7x. The factor is not applied (one measurement is not a model); it is disclosed."""
        if not self.ceiling_nbf or max_nbf <= self.ceiling_nbf:
            return ""
        return (
            f"; LOWER BOUND: {max_nbf} bf is {max_nbf / self.ceiling_nbf:.1f}x the largest size fitted "
            f"({self.ceiling_nbf} bf) and the {self.reference_iterations}-iteration reference count is assumed "
            "(measured at 235 bf: 79 iterations, 1.7x this prediction)"
        )


def load_measurements() -> dict:
    # One component per `joinpath` call: see tests/test_resource_joinpath.py. `smeltery` resolves to a plain
    # path in a source checkout, but a namespace or multi-location layout gives a `MultiplexedPath`, whose
    # `joinpath` took a single argument until Python 3.12.
    return json.loads(resources.files("smeltery").joinpath("data").joinpath(DATA_FILE).read_text(encoding="utf-8"))


def fit_rhf_calibration(record: dict) -> RhfCalibration:
    cal = sorted((s for s in record["samples"] if s["role"] == "calibration"), key=lambda s: s["n_basis_functions"])
    if len(cal) < 3:
        raise ValueError("need >= 3 calibration samples to fit a size exponent")
    x = [math.log(s["n_basis_functions"]) for s in cal]
    y = [math.log(s["seconds_per_pose"] / s["scf_iterations"]) for s in cal]
    mx, my = sum(x) / len(x), sum(y) / len(y)
    exponent = sum((a - mx) * (b - my) for a, b in zip(x, y, strict=True)) / sum((a - mx) ** 2 for a in x)
    ref = cal[len(cal) // 2]  # median-sized calibration molecule
    return RhfCalibration(
        record["basis"],
        ref["name"],
        ref["n_basis_functions"],
        ref["seconds_per_pose"],
        exponent,
        record["machine"],
        ceiling_nbf=cal[-1]["n_basis_functions"],
        reference_iterations=int(ref["scf_iterations"]),
    )


@lru_cache(maxsize=1)
def rhf_calibration() -> RhfCalibration:
    return fit_rhf_calibration(load_measurements())


def sto3g_basis_functions_strict(symbols: list[str]) -> int | None:
    """Like `sto3g_basis_functions`, but None for any element outside the table
    (the ported function counts those as 5, which is a guess)."""
    if any(s not in _STO3G_NBF for s in symbols):
        return None
    return sto3g_basis_functions(symbols)


# ---------------------------------------------------------------------------
# PBE+D3 tier (smeltery's own; measured, not structural)
# ---------------------------------------------------------------------------
#
# `FieldDftInteraction` runs ferric KS-DFT, which DOES have an XC grid, so
# unlike the RHF tier its cost scales with `DftSize.xc_fock_work` (nbf^2 x
# npts) -- the term that is paid EVERY SCF iteration. That is the model used
# here, anchored on a measured reference rather than on a fitted power law in
# nbf alone, which is what made the RHF estimate wrong by ~100x when
# extrapolated past its calibration ceiling.
#
# Reference: a 74-atom ligand from the gen-compare PocketXMol set, PBE/STO-3G,
# ferric b22183b (release, CPU; `gpu_status()` reports compiled=False), one
# worker on 2 cores with OPENBLAS/OMP threads pinned to 1:
#
#     vacuum              71.1 s, 16 SCF iterations, converged
#     624 point charges   80.7 s, 18 SCF iterations, converged
#
# The field leg costs 13% more, and that is the two extra ITERATIONS, not a
# larger per-iteration cost: point charges add a one-body term, not new
# two-electron work. Both legs are therefore given their own reference rather
# than assuming the field leg matches vacuum.
#
# Limits, stated so the number is not over-read:
# * it assumes the target converges in the reference's iteration count. For
#   DFT this is the documented weak point: the ferric alkanes all took exactly
#   10 iterations but danuglipron took 18, so a slow-converging chemistry is
#   UNDERESTIMATED in proportion. `DftSize.xc_fock_work`'s docstring says the
#   same thing;
# * it is single-worker wall time on the machine above; and
# * it says nothing about memory. Ask `dft_memory_gb` separately -- at
#   def2-SVP these same molecules spill the RI tensor to disk, which is a
#   performance cliff the time model does not see.

#: PBE/STO-3G reference, measured 2026-10-26 (see the comment block above).
PBE_REFERENCE = DftSize(n_atoms=74, n_basis_functions=246)
PBE_REFERENCE_VACUUM_SECONDS = 71.1
PBE_REFERENCE_FIELD_SECONDS = 80.7
PBE_REFERENCE_VACUUM_ITERATIONS = 16
PBE_REFERENCE_FIELD_ITERATIONS = 18
PBE_REFERENCE_MACHINE = "2 cores (taskset 0,1), OPENBLAS/OMP threads=1, ferric b22183b release CPU"


def pbe_seconds_per_pose(size: DftSize) -> float:
    """Wall seconds for ONE pose's vacuum + field PBE pair, at the reference's iteration count.

    Scales `xc_fock_work` from the measured reference, each leg from its own
    measurement. A LOWER BOUND for a chemistry that converges more slowly than
    the reference -- see the limits above.
    """
    return size.predicted_seconds(PBE_REFERENCE, PBE_REFERENCE_VACUUM_SECONDS) + size.predicted_seconds(
        PBE_REFERENCE, PBE_REFERENCE_FIELD_SECONDS
    )


def dft_memory_gb(size: DftSize, n_aux_functions: int) -> dict[str, float]:
    """The two resident terms that decide whether a KS-DFT run stays in core.

    `ao_cache` is chi + grad-chi over the grid; `ri_tensor` is the packed
    three-index `(P|mn)`. ferric spills the RI tensor to disk when it exceeds
    the memory budget and then RE-READS IT EVERY ITERATION, so exceeding the
    budget is a cliff, not a gradual tradeoff.
    """
    ri = ri_tensor_gb(size.n_basis_functions, n_aux_functions)
    return {"ao_cache_gb": size.ao_cache_gb, "ri_tensor_gb": ri, "total_gb": size.ao_cache_gb + ri}


def available_memory_gb() -> float | None:
    """Memory the machine can hand out right now, in GB, or None if it cannot be read.

    `MemAvailable` from /proc/meminfo: the kernel's own estimate of what a new allocation can get
    without swapping, which is the question that matters here. `MemFree` is the wrong field (it
    excludes reclaimable page cache) and psutil is not a dependency of this package.

    **This is a different question from `dft_memory_gb`**, which predicts what ONE calculation needs.
    A long-lived run was measured holding ~11 GB resident while its per-calculation prediction was
    ~2 GB, so a prediction that fits a budget says nothing about whether the machine has the room.
    Returns None rather than raising on a platform without /proc, so a caller can tell "no headroom"
    from "cannot tell" the way `estimate_memory` already does.
    """
    try:
        with open("/proc/meminfo") as fh:
            for line in fh:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) / 1024 / 1024  # kB -> GB
    except (OSError, ValueError, IndexError):
        return None
    return None
