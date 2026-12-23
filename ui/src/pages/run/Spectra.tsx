import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import type { Schemas } from "../../api/client";
import { spectraQuery, spectrumQuery } from "../../api/queries";
import { PlotlyFigure } from "../../components/PlotlyFigure";
import { useScheme } from "../../styles/scheme";
import { useRunId } from "./RunLayout";

const nm = (v: number | null) => (v === null ? "none found" : v.toFixed(1));

function signed(x: number): string {
  return `${x >= 0 ? "+" : "−"}${Math.abs(x).toFixed(1)}`;
}

/**
 * An excited-state run's spectra: the band each molecule's recorded roots broaden into, the roots as sticks, and the
 * numbers behind both. The figure is Python's (smeltery.gui.views.spectrum); the molecule and the line width live in
 * the URL, so a spectrum can be linked to.
 */
export function Spectra() {
  const runId = useRunId();
  const theme = useScheme();
  const [params, setParams] = useSearchParams();
  const spectra = useQuery(spectraQuery(runId));
  const data = spectra.data;
  const asked = params.get("candidate");
  const chosen = data?.molecules.find((m) => m.candidate === asked) ?? data?.molecules[0];
  const width = lineWidth(params.get("fwhm"), data?.line_width_eV);
  const figure = useQuery({
    ...spectrumQuery(runId, chosen?.candidate ?? "", width, theme),
    enabled: chosen !== undefined,
    placeholderData: keepPreviousData, // dragging the width redraws in place instead of blinking to empty
  });
  const set = (key: "candidate" | "fwhm", value: string) => {
    const next = new URLSearchParams(params);
    next.set(key, value);
    setParams(next, { replace: true });
  };

  return (
    <div className="body">
      <main className="work">
        <h1>Absorption spectra</h1>
        {spectra.isError ? (
          <div className="banner" role="alert">
            {spectra.error.message}
          </div>
        ) : null}
        {spectra.isPending ? <p className="empty-state">Reading the recorded excitations…</p> : null}
        {data && chosen ? (
          <>
            <p className="lede">
              Every excitation the run computed{data.method ? <> with <code>{data.method}</code></> : null}, as sticks,
              and the curve they make when each is given a Gaussian line. The line width is a choice for reading, not a
              result: it changes the curve and nothing the run ranked.
            </p>
            <div className="controls">
              <div>
                <label htmlFor="spectrum-molecule">Molecule</label>
                <select
                  id="spectrum-molecule"
                  value={chosen.candidate}
                  onChange={(e) => set("candidate", e.target.value)}
                >
                  {data.molecules.map((m) => (
                    <option key={m.candidate} value={m.candidate}>
                      {m.candidate}
                      {m.candidate === data.parent ? " (parent)" : ""}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label htmlFor="spectrum-width">Line width: {width.toFixed(2)} eV</label>
                <input
                  id="spectrum-width"
                  type="range"
                  min={data.line_width_eV.min}
                  max={data.line_width_eV.max}
                  step={0.05}
                  value={width}
                  onChange={(e) => set("fwhm", e.target.value)}
                />
              </div>
            </div>
            {figure.isError ? (
              <p className="empty-state">The spectrum could not be drawn: {figure.error.message}</p>
            ) : null}
            {figure.data ? <PlotlyFigure figure={figure.data} name="spectrum" /> : null}
            {data.shift_nm !== null ? (
              <p className="lede" data-testid="spectrum-shift">
                The calibration moved every band by {signed(data.shift_nm)} nm. It was measured on bands only, so it
                moves the line marked “band”; the curve and the sticks are where the method put them.
              </p>
            ) : null}
            <h2>Bands</h2>
            {data.rule ? (
              <p className="lede">
                Read as the band: {data.rule}
                {data.f_bright !== null ? `, with f_bright = ${data.f_bright}` : ""}.
                {data.floor_nm > 0
                  ? ` Bands within ${data.floor_nm.toFixed(0)} nm of each other are not told apart by this run.`
                  : ""}
              </p>
            ) : null}
            <table className="grid" aria-label="Bands">
              <thead>
                <tr>
                  <th>Molecule</th>
                  <th className="num">Band, computed (nm)</th>
                  {data.shift_nm !== null ? <th className="num">Calibrated (nm)</th> : null}
                  <th className="num">
                    {data.target_nm === null ? "From target (nm)" : `From ${data.target_nm} nm (nm)`}
                  </th>
                </tr>
              </thead>
              <tbody>
                {data.molecules.map((m) => (
                  <tr key={m.candidate} className={m.candidate === chosen.candidate ? "selected" : undefined}>
                    <td>
                      <button
                        type="button"
                        className="link"
                        aria-label={`Show the spectrum of ${m.candidate}`}
                        aria-pressed={m.candidate === chosen.candidate}
                        onClick={() => set("candidate", m.candidate)}
                      >
                        {m.candidate}
                      </button>
                      {m.candidate === data.parent ? " (parent)" : ""}
                    </td>
                    <td className="num">{nm(m.lambda_max_nm)}</td>
                    {data.shift_nm !== null ? <td className="num">{nm(m.band_nm)}</td> : null}
                    <td className="num">{m.target_offset_nm === null ? "—" : m.target_offset_nm.toFixed(1)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <Excitations molecule={chosen} />
          </>
        ) : null}
      </main>
    </div>
  );
}

/** Every root of one molecule, conformer by conformer: the numbers under the sticks. */
function Excitations({ molecule }: { molecule: Schemas["MoleculeSpectrum"] }) {
  const many = molecule.conformers.length > 1;
  return (
    <>
      <h2>Excitations of {molecule.candidate}</h2>
      <table className="grid" aria-label={`Excitations of ${molecule.candidate}`}>
        <thead>
          <tr>
            {many ? <th className="num">Conformer</th> : null}
            <th className="num">Root</th>
            <th className="num">Energy (eV)</th>
            <th className="num">Wavelength (nm)</th>
            <th className="num">Oscillator strength</th>
            <th>Read as</th>
          </tr>
        </thead>
        <tbody>
          {molecule.conformers.map((roots, k) =>
            roots.map((r) => (
              <tr key={`${k}-${r.root}`}>
                {many ? <td className="num">{k}</td> : null}
                <td className="num">{r.root}</td>
                <td className="num">{r.energy_eV.toFixed(3)}</td>
                <td className="num">{r.wavelength_nm.toFixed(1)}</td>
                <td className="num">{r.oscillator_strength === null ? "not given" : r.oscillator_strength.toFixed(3)}</td>
                <td>{r.is_band ? "the band" : ""}</td>
              </tr>
            )),
          )}
        </tbody>
      </table>
    </>
  );
}

/** The width in the URL when it is one the API draws, else the API's default (0.3 until it has answered). */
function lineWidth(raw: string | null, allowed: Schemas["LineWidth"] | undefined): number {
  const v = raw === null || raw === "" ? NaN : Number(raw);
  if (!allowed) return Number.isFinite(v) ? v : 0.3;
  return v >= allowed.min && v <= allowed.max ? v : allowed.default;
}
