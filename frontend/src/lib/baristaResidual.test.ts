import { describe, expect, it } from "vitest";
import { clampResidual, RESIDUAL_INPUT, residualFields } from "./baristaResidual";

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

  it("caps a percentage at 100, so an over-full share never reaches the server", () => {
    expect(residualFields(150, "pct_salary", expenses)).toEqual({ residual_share: "1" });
    expect(residualFields(150, "pct_expenses", expenses)).toEqual({ residual_monthly: "3000.00" });
  });
});

describe("RESIDUAL_INPUT", () => {
  it("bounds a percentage at 0 to 100 and an amount at 0", () => {
    expect(RESIDUAL_INPUT.pct_salary).toEqual({ min: 0, max: 100, step: 5 });
    expect(RESIDUAL_INPUT.pct_expenses).toEqual({ min: 0, max: 100, step: 5 });
    expect(RESIDUAL_INPUT.eur).toEqual({ min: 0, step: 50 });
  });
});

describe("clampResidual", () => {
  it("bounds the value the box shows to what the request sends", () => {
    // The box once kept 150 while the request carried 100 %.
    expect(clampResidual(150, "pct_salary")).toBe(100);
    expect(clampResidual(150, "pct_expenses")).toBe(100);
    expect(clampResidual(-5, "pct_salary")).toBe(0);
    expect(clampResidual(150, "eur")).toBe(150);
    expect(residualFields(clampResidual(150, "pct_salary"), "pct_salary", expenses)).toEqual(
      residualFields(150, "pct_salary", expenses),
    );
  });
});
