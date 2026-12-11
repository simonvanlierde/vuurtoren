import { describe, expect, it } from "vitest";
import { aggregateFlowsByYear, isPartialYear, yearLabel } from "./flowTotals";

/** `n + 1` month-start labels from `start`: the engine's shape, index 0 the opening position. */
function labels(start: string, n: number): string[] {
  const [y, m] = start.split("-").map(Number);
  return Array.from({ length: n + 1 }, (_, i) => {
    const total = y * 12 + (m - 1) + i;
    return `${Math.floor(total / 12)}-${String((total % 12) + 1).padStart(2, "0")}-01`;
  });
}

function flows(n: number, perMonth: number) {
  const series = [0, ...Array(n).fill(perMonth)];
  return {
    income: series,
    expenses: Array(n + 1).fill(0),
    contributions: Array(n + 1).fill(0),
    housing: Array(n + 1).fill(0),
  };
}

describe("aggregateFlowsByYear", () => {
  it("puts a year's twelve months in that year: the 1 January label closes December", () => {
    // Labels 2026-01-01 … 2027-01-01, flows on indices 1..12 (January..December 2026).
    expect(aggregateFlowsByYear(labels("2026-01-01", 12), flows(12, 100))).toEqual([
      {
        year: 2026,
        incomeCents: 1200_00,
        expensesCents: 0,
        contributionsCents: 0,
        housingCents: 0,
        months: 12,
      },
    ]);
  });

  it("skips the opening position at index 0", () => {
    const result = aggregateFlowsByYear(["2026-03-01", "2026-04-01"], {
      income: [999, 3000],
      expenses: [0, 1000],
      contributions: [0, 500],
      housing: [0, 800],
    });
    expect(result).toEqual([
      {
        year: 2026,
        incomeCents: 300_000,
        expensesCents: 100_000,
        contributionsCents: 50_000,
        housingCents: 80_000,
        months: 1,
      },
    ]);
  });

  it("counts the months at both ends so a partial year can be told apart", () => {
    // A start in December: one month of 2026, a whole 2027, three months of 2028.
    const result = aggregateFlowsByYear(labels("2026-12-01", 16), flows(16, 10));
    expect(result.map((y) => [y.year, y.months, y.incomeCents])).toEqual([
      [2026, 1, 10_00],
      [2027, 12, 120_00],
      [2028, 3, 30_00],
    ]);
  });

  it("returns nothing for the opening position alone", () => {
    expect(aggregateFlowsByYear(["2026-01-01"], flows(0, 0))).toEqual([]);
  });

  it("rounds fractional euros to whole cents without drifting across many months", () => {
    const [year] = aggregateFlowsByYear(labels("2026-01-01", 12), flows(12, 1000.005));
    expect(year.incomeCents).toBe(12 * Math.round(1000.005 * 100));
  });
});

describe("yearLabel", () => {
  const template = "{year} ({months} of 12 months)";

  it.each([
    [1, true, "2026 (1 of 12 months)"],
    [11, true, "2026 (11 of 12 months)"],
    [12, false, "2026"],
  ])("a year of %i months is partial: %s", (months, partial, label) => {
    expect(isPartialYear({ months })).toBe(partial);
    expect(yearLabel({ year: 2026, months }, template)).toBe(label);
  });
});
