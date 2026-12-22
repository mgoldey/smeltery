import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { NoPoseOutput } from "./PosePicker";

/**
 * A run with no poses is one of two things. An old record predates pose output, and re-running it is the fix. An
 * excited-state screen never makes poses, and telling its reader to re-run it (hours) for poses it will never have
 * was the wrong message on the azo-dyes example.
 */
describe("NoPoseOutput", () => {
  afterEach(cleanup);

  it("tells an old record's reader that re-running it shows the poses", () => {
    render(<NoPoseOutput />);
    expect(screen.getByRole("alert").textContent).toContain("predates pose output");
  });

  it("says a run whose method makes no poses has none, and does not ask for a re-run", () => {
    render(<NoPoseOutput makesPoses={false} />);
    const text = screen.getByTestId("no-poses-by-design").textContent ?? "";
    expect(text).toContain("has no poses");
    expect(text).not.toContain("Re-run");
    expect(screen.queryByRole("alert")).toBeNull();
  });
});
