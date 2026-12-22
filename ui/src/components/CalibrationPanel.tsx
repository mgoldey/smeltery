import type { components } from "../api/schema";

export type CalibrationData = components["schemas"]["Calibration"];

const CHECK_LABEL: Record<string, string> = {
  constant_shift: "A constant shift is the right correction",
  loo_stability: "No one dye moves the shift much",
  per_class: "Every class fits the shift",
  coverage: "Enough reference dyes",
};

function signed(x: number): string {
  return `${x >= 0 ? "+" : "−"}${Math.abs(x).toFixed(1)}`;
}

/**
 * What a `[calibration]` step did before the cut (smeltery.excited_calibration): the shift added to every band, the
 * floor it measured, and its four methodology checks, each with a word that says it passed or failed (never colour
 * alone). A failed check does not stop a run, so this is where a reader learns the correction may not be trusted.
 */
export function CalibrationPanel({ data }: { data: CalibrationData | null | undefined }) {
  if (!data) return null;
  const failed = data.checks.filter((c) => !c.passed).length;
  const outside = data.outside ?? [];
  return (
    <section aria-label="Calibration" data-testid="calibration">
      <h2>Calibrated against the lab</h2>
      <p className="lede">
        {data.n} reference dyes with measured bands were computed by this method. Every band here is shifted by{" "}
        <strong>{signed(data.shift_nm)} nm</strong>, which brings their mean error from {data.mae_before_nm.toFixed(1)}{" "}
        to {data.mae_after_nm.toFixed(1)} nm. Left out one at a time, the error is {data.loo_mae_nm.toFixed(1)} nm: that
        is the floor the cut uses.{" "}
        {failed
          ? `${failed} of ${data.checks.length} checks failed: read them before trusting the order.`
          : "Every check passed."}
      </p>
      <table className="grid" aria-label="Calibration checks">
        <thead>
          <tr>
            <th>Check</th>
            <th>Result</th>
            <th>What was measured</th>
          </tr>
        </thead>
        <tbody>
          {data.checks.map((c) => (
            <tr key={c.name}>
              <td>{CHECK_LABEL[c.name] ?? c.name}</td>
              <td className="status" data-state={c.passed ? "succeeded" : "failed"}>
                {c.passed ? "passed" : "failed"}
              </td>
              <td>
                {c.value === null ? "" : `${Number.isInteger(c.value) ? c.value : c.value.toFixed(2)}: `}
                {c.says}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {data.classes.length ? (
        <details>
          <summary>Residual by class, after the shift</summary>
          <table className="grid" aria-label="Residual by class">
            <thead>
              <tr>
                <th>Class</th>
                <th className="num">Dyes</th>
                <th className="num">Mean residual (nm)</th>
                <th>Fits the shift</th>
              </tr>
            </thead>
            <tbody>
              {data.classes.map((k) => (
                <tr key={k.name}>
                  <td>{k.name}</td>
                  <td className="num">{k.n}</td>
                  <td className="num">{signed(k.mean_residual_nm)}</td>
                  <td>{!k.checked ? "one dye: not checked" : k.flagged ? "no: added to the error of its candidates" : "yes"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </details>
      ) : null}
      {Object.keys(data.skipped ?? {}).length ? (
        <p className="lede" data-testid="calibration-skipped">
          Left out of the fit: {Object.entries(data.skipped ?? {}).map(([n, why]) => `${n} (${why})`).join("; ")}.
        </p>
      ) : null}
      {outside.length ? (
        <p className="lede" data-testid="calibration-outside">
          No reference dye closely resembles {outside.join(", ")} (Tanimoto under 0.3): the shift is applied to them,
          but was not measured on dyes like them.
          {data.classes.some((k) => k.flagged)
            ? " Each is still matched to its nearest reference dye, however distant, and if that dye's class does not fit the shift, the class's error is added to its uncertainty. For these candidates that match is a guess."
            : ""}
        </p>
      ) : null}
    </section>
  );
}
