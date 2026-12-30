"""One molecule's absorption spectrum from an `[excited_states]` run: the band its roots broaden into on top, the
roots themselves as sticks underneath, on one wavelength axis.

The roots are the recorded ones and the band is the one the run read (`run_view.spectra`); the only thing made here is
the broadening (`excited.broadened_spectrum`), whose width is the reader's choice and not a result. What the figure
says about its own limits:

* The band is drawn with the cut's floor either side: two bands closer than that are not told apart by this method.
* A `[calibration]` shift was measured on bands, so only the band's mark is moved by it. The curve and the sticks stay
  where the method computed them.
* A run computes the lowest `n_roots` only. Past the highest of them the curve is not low absorption but no
  calculation, so that stretch is shaded and named.
"""

from __future__ import annotations

import math

from ._style import BAND, GRID, INK, INK_MUTED, KEPT, NOT_KEPT, layout

#: The Gaussian full width at half maximum (eV) a spectrum opens with: `broadened_spectrum`'s own default.
FWHM_EV = 0.3
#: The widths a reader may ask for. Narrower than the first the 1 nm grid cannot draw; wider, every band is one hump.
FWHM_RANGE_EV = (0.05, 1.0)


def spectrum_figure(table: list[dict], run, candidate: str, fwhm_eV: float = FWHM_EV):
    """`table` is `run_view.spectra(run)`. The axes span every molecule of the run, so stepping through them compares
    positions and heights by eye; the parent's curve stays behind an analogue's."""
    from plotly.subplots import make_subplots

    from smeltery.excited import HC_EV_NM

    if not FWHM_RANGE_EV[0] <= fwhm_eV <= FWHM_RANGE_EV[1]:
        raise ValueError(f"the line width must be {FWHM_RANGE_EV[0]:g} to {FWHM_RANGE_EV[1]:g} eV, got {fwhm_eV:g}")
    by = {s["candidate"]: s for s in table}
    if candidate not in by:
        raise KeyError(f"no spectrum recorded for {candidate!r}; molecules: {', '.join(by)}")
    spec = by[candidate]
    results = run.record["results"]
    target = ((run.record["inputs"].get("excited_states")) or {}).get("target_nm")
    shift = (results.get("calibration") or {}).get("shift_nm")
    shown = band_nm(run, candidate)

    lo, hi = _span(table, [target, *(band_nm(run, n) for n in by)])
    grid = list(range(lo, hi + 1))
    curves = {n: _curve(s, grid, fwhm_eV) for n, s in by.items()}
    is_parent = candidate == run.parent
    kept = None if run.survivors is None else set(run.survivors)
    colour = INK if is_parent or kept is None else KEPT if candidate in kept else NOT_KEPT

    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.62, 0.38], vertical_spacing=0.06)
    if not is_parent and run.parent in curves:
        fig.add_scatter(
            x=grid,
            y=curves[run.parent],
            mode="lines",
            name=f"{run.parent} (parent)",
            line={"color": INK_MUTED, "width": 1.5, "dash": "dot"},
            hovertemplate=f"{run.parent} (parent)<br>%{{x}} nm: %{{y:.2f}}<extra></extra>",
            row=1,
            col=1,
        )
    fig.add_scatter(
        x=grid,
        y=curves[candidate],
        mode="lines",
        name=f"{candidate} (parent)" if is_parent else candidate,
        line={"color": colour, "width": 2.5},
        hovertemplate=f"{candidate}<br>%{{x}} nm: %{{y:.2f}}<extra></extra>",
        row=1,
        col=1,
    )

    # One stick per root of every conformer; the root the run read as the band is the filled one.
    sticks_x: list[float | None] = []
    sticks_y: list[float | None] = []
    heads: dict[bool, list[list]] = {True: [], False: []}
    many = len(spec["conformers"]) > 1
    for k, conf in enumerate(spec["conformers"]):
        for i, (e, f) in enumerate(zip(conf["energies_eV"], conf["oscillator_strengths"], strict=True)):
            if e is None or e <= 0 or f is None:
                continue
            nm = HC_EV_NM / e
            sticks_x += [nm, nm, None]
            sticks_y += [0.0, f, None]
            heads[i == conf["band_root"]].append([nm, f, i + 1, e, k])
    fig.add_scatter(
        x=sticks_x,
        y=sticks_y,
        mode="lines",
        name="stick",
        line={"color": colour, "width": 2},
        showlegend=False,
        hoverinfo="skip",
        row=2,
        col=1,
    )
    for is_band, name in ((False, "computed excitation"), (True, "read as the band")):
        if not heads[is_band]:
            continue
        fig.add_scatter(
            x=[h[0] for h in heads[is_band]],
            y=[h[1] for h in heads[is_band]],
            mode="markers",
            name=name,
            marker={
                "size": 10 if is_band else 7,
                "color": colour if is_band else "rgba(0,0,0,0)",
                "line": {"width": 2, "color": colour},
            },
            customdata=[h[2:] for h in heads[is_band]],
            hovertemplate="root %{customdata[0]}"
            + (", conformer %{customdata[2]}" if many else "")
            + "<br>%{x:.1f} nm (%{customdata[1]:.3f} eV)<br>oscillator strength %{y:.3f}<extra></extra>",
            row=2,
            col=1,
        )

    top = max((v for c in curves.values() for v in c), default=0.0) or 1.0
    strengths = [f for s in table for c in s["conformers"] for f in c["oscillator_strengths"] if f is not None]
    tallest = max(strengths, default=0.0) or 1.0
    layout(fig, title=f"{candidate}: absorption, {fwhm_eV:g} eV lines", height=520)
    fig.update_yaxes(title_text="absorption (f per eV)", range=[0, 1.06 * top], row=1, col=1)
    fig.update_yaxes(title_text="oscillator strength f", range=[0, 1.12 * tallest], row=2, col=1)
    fig.update_xaxes(range=[lo, hi])
    fig.update_xaxes(title_text="wavelength (nm)", row=2, col=1)
    fig.update_layout(margin={"t": 90}, legend={"y": -0.14})
    _mark(fig, spec, lo, hi, target, shown, shift, run.floor)
    return fig


def band_nm(run, candidate: str) -> float | None:
    """The band the run ranked, its mean over the conformers: the calibrated one when the run was calibrated. None when
    a conformer had no band."""
    per_pose = (run.record["results"].get("per_pose") or {}).get(candidate) or {}
    values = per_pose.get("lambda_calibrated_nm") or per_pose.get("lambda_max_nm") or []
    if not values or any(v is None for v in values):
        return None
    return sum(values) / len(values)


def _curve(spec: dict, grid: list[int], fwhm_eV: float) -> list[float]:
    from smeltery.excited import Spectrum, broadened_spectrum

    def num(xs) -> tuple[float, ...]:
        return tuple(math.nan if x is None else float(x) for x in xs)

    conformers = [Spectrum(num(c["energies_eV"]), num(c["oscillator_strengths"])) for c in spec["conformers"]]
    return [round(float(v), 5) for v in broadened_spectrum(conformers, grid, fwhm_eV, spec["weights"])]


def _span(table: list[dict], marks: list[float | None]) -> tuple[int, int]:
    """The wavelengths drawn: every root of every molecule with room for a line of the default width, and every mark.
    The same whatever width is asked for, so changing it moves the curve and never the axis."""
    from smeltery.excited import HC_EV_NM

    roots = [e for s in table for c in s["conformers"] for e in c["energies_eV"] if e is not None and e > 0]
    at = [m for m in marks if m is not None]
    ends = [m + d for m in at for d in (-20.0, 20.0)]
    if roots:
        # never past half the lowest root's energy: a wide line on a far-red root would run to infinite wavelength
        reddest = max(min(roots) - 1.5 * FWHM_EV, min(roots) / 2)
        ends += [HC_EV_NM / (max(roots) + FWHM_EV), HC_EV_NM / reddest]
    return (math.floor(min(ends)), math.ceil(max(ends))) if ends else (200, 800)


def _mark(fig, spec: dict, lo: int, hi: int, target, band: float | None, shift: float | None, floor: float) -> None:
    """The three things read against the curve: where the calculation stops, the band with its floor, the target."""
    from smeltery.excited import HC_EV_NM

    # each conformer stops at its own highest root; the curve is whole only where every one of them has roots
    highest = [max(e for e in c["energies_eV"] if e is not None) for c in spec["conformers"] if any(c["energies_eV"])]
    if highest:
        stop = HC_EV_NM / min(highest)
        if stop > lo:
            fig.add_shape(
                name="not-computed",
                type="rect",
                xref="x",
                yref="paper",
                x0=lo,
                x1=stop,
                y0=0,
                y1=1,
                fillcolor=GRID,
                opacity=0.6,
                line={"width": 0},
                layer="below",
            )
            fig.add_annotation(
                text="not computed",
                x=lo,
                xanchor="left",
                y=0.985,
                yanchor="top",
                yref="paper",
                showarrow=False,
                textangle=0,
                font={"size": 11, "color": INK_MUTED},
            )
    # the two labels sit above the plot, each growing away from the other, since a good dye's band is near the target
    right = band is None or target is None or target >= band
    if band is not None:
        if floor > 0:
            fig.add_shape(
                name="band-floor",
                type="rect",
                xref="x",
                yref="paper",
                x0=max(lo, band - floor),
                x1=min(hi, band + floor),
                y0=0,
                y1=1,
                fillcolor=BAND,
                line={"width": 0},
                layer="below",
            )
        moved = "" if shift is None else f", {'+' if shift >= 0 else '−'}{abs(shift):.1f} calibration"
        within = f" ± {floor:.0f}" if floor > 0 else ""
        _line(fig, "band", band, f"band {band:.0f}{within} nm{moved}", INK, "solid", "right" if right else "left")
    if target is not None:
        _line(fig, "target", target, f"target {target:g} nm", INK_MUTED, "dash", "left" if right else "right")


def _line(fig, name: str, x: float, text: str, colour: str, dash: str, anchor: str) -> None:
    fig.add_shape(
        name=name,
        type="line",
        xref="x",
        yref="paper",
        x0=x,
        x1=x,
        y0=0,
        y1=1,
        line={"color": colour, "width": 1.5, "dash": dash},
    )
    fig.add_annotation(
        text=text,
        x=x,
        xanchor=anchor,
        y=1.0,
        yanchor="bottom",
        yref="paper",
        showarrow=False,
        font={"size": 11, "color": colour},
    )
