import { expect, test } from "vitest";
import type { ActualMonth, CashFlow } from "./api";
import { planVersusActual } from "./planVsActual";

const flow = (patch: Partial<CashFlow>): CashFlow => ({
  id: 1,
  household_id: 1,
  label: "Groceries",
  amount_monthly: "400.00",
  kind: "expense",
  owner_person_id: null,
  target_account_id: null,
  start_date: null,
  end_date: null,
  inflation_linked: true,
  ...patch,
});

const month = (m: string, spending: string, household_id = 1): ActualMonth => ({
  household_id,
  month: m,
  spending,
});

test("each actual month is set against the expense flows that run in it", () => {
  const flows = [
    flow({ id: 1, amount_monthly: "1250.00" }),
    // Runs from March: a flow's bounds are inclusive, as the engine's flow_active.
    flow({ id: 2, amount_monthly: "400.00", start_date: "2026-03-01" }),
    flow({ id: 3, amount_monthly: "50.00", end_date: "2026-02-01" }),
    // Not spending: income and contributions, and another household's flow.
    flow({ id: 4, kind: "income", amount_monthly: "3000.00" }),
    flow({ id: 5, kind: "contribution", amount_monthly: "500.00" }),
    flow({ id: 6, household_id: 2, amount_monthly: "999.00" }),
  ];
  const rows = planVersusActual(1, flows, [
    month("2026-03-01", "1600.00"),
    month("2026-02-01", "1350.50"),
    month("2026-02-01", "1.00", 2),
  ]);
  expect(rows).toEqual([
    { month: "2026-02-01", planCents: 130000, actualCents: 135050, differenceCents: 5050 },
    { month: "2026-03-01", planCents: 165000, actualCents: 160000, differenceCents: -5000 },
  ]);
});

test("a flow starting mid-month first runs the month after", () => {
  const rows = planVersusActual(
    1,
    [flow({ start_date: "2026-03-15" })],
    [month("2026-03-01", "0.00"), month("2026-04-01", "0.00")],
  );
  expect(rows.map((r) => r.planCents)).toEqual([0, 40000]);
});

test("only the last twelve months are shown", () => {
  const months = Array.from({ length: 14 }, (_, i) =>
    month(`${2025 + Math.floor(i / 12)}-${String((i % 12) + 1).padStart(2, "0")}-01`, "1.00"),
  );
  const rows = planVersusActual(1, [], months);
  expect(rows).toHaveLength(12);
  expect(rows[0].month).toBe("2025-03-01");
  expect(rows.at(-1)?.month).toBe("2026-02-01");
});
