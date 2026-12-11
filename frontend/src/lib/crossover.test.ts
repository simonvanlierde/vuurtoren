import { describe, expect, it } from "vitest";
import type { ProjectionResponse } from "./api";
import { crossoverMonth, crossoverRows } from "./crossover";

describe("crossoverRows", () => {
  it("names the month the flows happened in, not the label that closes it", () => {
    // Index 0 is the opening position; index i records the month that starts at months[i-1].
    const data = {
      months: ["2026-01-01", "2026-02-01", "2026-03-01", "2026-04-01"],
      investment_income: [[0, 100, 200, 300]],
      flow_totals: { expenses: [0, 250, 250, 250] },
    } as unknown as ProjectionResponse;
    const rows = crossoverRows(data);
    expect(rows.map((r) => [r.month, r.passive, r.expense])).toEqual([
      ["2026-01-01", 100, 250],
      ["2026-02-01", 200, 250],
      ["2026-03-01", 300, 250],
    ]);
    expect(crossoverMonth(rows)).toBe("2026-03-01");
  });
});
