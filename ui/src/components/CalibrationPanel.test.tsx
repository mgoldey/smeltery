import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { CalibrationPanel, type CalibrationData } from "./CalibrationPanel";

const DATA: CalibrationData = {
  shift_nm: 15.4,
  n: 27,
  mae_before_nm: 50.4,
  mae_after_nm: 49.3,
  loo_mae_nm: 52.6,
  passed: false,
  checks: [
    { name: "constant_shift", passed: true, value: 1.07, limit: 1, says: "slope of lab vs computed" },
    { name: "per_class", passed: false, value: 1, limit: 0, says: "classes beyond two standard errors: charged-styryl" },
  ],
  classes: [
    { name: "charged-styryl", n: 3, mean_residual_nm: 80.2, checked: true, flagged: true },
    { name: "bodipy", n: 1, mean_residual_nm: 109.7, checked: false, flagged: false },
  ],
  outside: ["meo-btz-nme2"],
};

describe("CalibrationPanel", () => {
  afterEach(cleanup);

  it("says the shift, the floor and which checks failed, in words", () => {
    render(<CalibrationPanel data={DATA} />);
    const text = screen.getByTestId("calibration").textContent ?? "";
    expect(text).toContain("+15.4 nm");
    expect(text).toContain("1 of 2 checks failed");
    expect(screen.getByText("failed")).toBeTruthy();
    expect(screen.getByText("passed")).toBeTruthy();
    expect(screen.getByText("no: added to the error of its candidates")).toBeTruthy();
    expect(screen.getByTestId("calibration-outside").textContent).toContain("meo-btz-nme2");
    // a dye nothing resembles can still carry a flagged class's error: the note has to say why
    expect(screen.getByTestId("calibration-outside").textContent).toContain("nearest reference dye, however distant");
  });

  it("renders nothing for an uncalibrated run", () => {
    const { container } = render(<CalibrationPanel data={null} />);
    expect(container.innerHTML).toBe("");
  });
});
