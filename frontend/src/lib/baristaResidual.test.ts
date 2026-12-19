import { describe, expect, it } from "vitest";
import { residualFields } from "./baristaResidual";

const expenses = 3000;

describe("residualFields", () => {
  it("passes euros through untouched", () => {
    expect(residualFields(1500, "eur", expenses)).toEqual({ residual_monthly: "1500.00" });
  });

  it("sends a % of salary as a share, for the server to apply to the income that stops", () => {
    // The panel cannot know that set: it depends on the date, and an AOW that starts
    // later is owned income too. Summing it here once made "50%" pay 65% of the salary.
    expect(residualFields(50, "pct_salary", expenses)).toEqual({ residual_share: "0.5" });
  });

  it("reads a percentage against expenses — the baristaFIRE framing", () => {
    // "I want the job to cover half my spending" is the question people actually ask.
    expect(residualFields(50, "pct_expenses", expenses)).toEqual({ residual_monthly: "1500.00" });
  });

  it("rounds an amount to whole cents rather than trailing a float", () => {
    expect(residualFields(33.333, "pct_expenses", expenses)).toEqual({
      residual_monthly: "999.99",
    });
  });

  it("floors at zero — a negative residual is not a thing", () => {
    expect(residualFields(-10, "eur", expenses)).toEqual({ residual_monthly: "0.00" });
    expect(residualFields(-10, "pct_salary", expenses)).toEqual({ residual_share: "0" });
  });
});
