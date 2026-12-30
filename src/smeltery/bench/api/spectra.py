"""An excited-state run's absorption spectra: every root the run recorded, and the figure drawn from them. The roots
come from `smeltery.run_view.spectra`, which checks them against the run record; the figure from
`smeltery.gui.views.spectrum`. A run with no `[excited_states]` step answers 409 and says so."""

from __future__ import annotations

import json
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from smeltery import run_view as R
from smeltery.excited import HC_EV_NM
from smeltery.gui.views._style import themed
from smeltery.gui.views.spectrum import FWHM_EV, FWHM_RANGE_EV, band_nm, spectrum_figure

from .common import run

router = APIRouter(prefix="/api", tags=["runs"])


class Root(BaseModel):
    #: 1 is the lowest
    root: int
    energy_eV: float
    wavelength_nm: float
    oscillator_strength: float | None = Field(description="None where the method gives none (delta-SCF)")
    is_band: bool = Field(description="the root the run read as this conformer's absorption band")


class MoleculeSpectrum(BaseModel):
    candidate: str
    #: one list of roots per conformer, ascending in energy
    conformers: list[list[Root]]
    lambda_max_nm: float | None = Field(description="the band as computed, the mean over conformers")
    band_nm: float | None = Field(description="the band the cut ranked: calibrated when the run was, else as computed")
    target_offset_nm: float | None = Field(description="its distance from the target, the mean over conformers")


class LineWidth(BaseModel):
    """The Gaussian width (full width at half maximum, eV) a spectrum may be drawn with."""

    default: float
    min: float
    max: float


class Spectra(BaseModel):
    """`results.excited_records` of a run, in config order. Only the widths are not from the run."""

    parent: str
    method: str | None = Field(description="the level of theory's id")
    rule: str | None = Field(description="how the band was read off the roots, in the record's words")
    f_bright: float | None
    target_nm: float | None
    shift_nm: float | None = Field(description="what [calibration] moved every band by; None for an uncalibrated run")
    floor_nm: float
    molecules: list[MoleculeSpectrum]
    line_width_eV: LineWidth


def _spectra(r: R.Run) -> list[dict]:
    try:
        return R.spectra(r)
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e


def _mean(values: list[float | None] | None) -> float | None:
    got = [v for v in values or [] if v is not None]
    return sum(got) / len(got) if got and len(got) == len(values or []) else None


def _roots(conformer: dict) -> list[Root]:
    pairs = zip(conformer["energies_eV"], conformer["oscillator_strengths"], strict=True)
    return [
        Root(
            root=i + 1,
            energy_eV=e,
            wavelength_nm=HC_EV_NM / e,
            oscillator_strength=f,
            is_band=i == conformer["band_root"],
        )
        for i, (e, f) in enumerate(pairs)
        if e is not None and e > 0
    ]


@router.get("/runs/{run_id}/spectra", response_model=Spectra)
def run_spectra(request: Request, run_id: str) -> Spectra:
    r = run(request, run_id)
    table = _spectra(r)
    results = r.record["results"]
    per_pose = results.get("per_pose") or {}
    first = table[0]
    return Spectra(
        parent=r.parent,
        method=first["method_tier"],
        rule=first["rule"],
        f_bright=first["f_bright"],
        target_nm=(r.record["inputs"].get("excited_states") or {}).get("target_nm"),
        shift_nm=(results.get("calibration") or {}).get("shift_nm"),
        floor_nm=r.floor,
        molecules=[
            MoleculeSpectrum(
                candidate=s["candidate"],
                conformers=[_roots(c) for c in s["conformers"]],
                lambda_max_nm=_mean(per_pose.get(s["candidate"], {}).get("lambda_max_nm")),
                band_nm=band_nm(r, s["candidate"]),
                target_offset_nm=_mean(per_pose.get(s["candidate"], {}).get("target_offset_nm")),
            )
            for s in table
        ],
        line_width_eV=LineWidth(default=FWHM_EV, min=FWHM_RANGE_EV[0], max=FWHM_RANGE_EV[1]),
    )


@router.get("/runs/{run_id}/spectrum")
def run_spectrum(
    request: Request,
    run_id: str,
    candidate: str,
    fwhm_eV: float = Query(default=FWHM_EV, ge=FWHM_RANGE_EV[0], le=FWHM_RANGE_EV[1]),
    theme: Literal["light", "dark"] = "light",
) -> dict[str, Any]:
    """One molecule's spectrum as Plotly JSON, coloured for `theme`: the recorded roots as sticks and the band they
    broaden into with Gaussian lines `fwhm_eV` wide. The browser draws it and never re-derives it."""
    r = run(request, run_id)
    table = _spectra(r)
    if candidate not in r.candidates:
        raise HTTPException(status_code=400, detail=f"no candidate {candidate!r}")
    return themed(json.loads(spectrum_figure(table, r, candidate, fwhm_eV).to_json()), theme)
