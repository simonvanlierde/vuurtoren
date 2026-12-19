/** Plan against actual: each month a budgeting-app import measured, beside the spending the
 * plan's expense flows set for that month. */
import type { ActualMonth, CashFlow } from "./api";
import { toCents } from "./money";

export type PlanActualRow = {
  month: string;
  planCents: number;
  actualCents: number;
  /** Actual less plan: positive is spending over the plan. */
  differenceCents: number;
};

/** The months shown: the latest year, as the import's own window. */
const SHOWN = 12;

/** A flow pays from the 1st on or after its start through its end, both inclusive:
 * the engine's `flow_active`. ISO dates compare as strings. */
const runs = (f: CashFlow, month: string) =>
  (f.start_date == null || f.start_date <= month) && (f.end_date == null || month <= f.end_date);

/** The household's latest twelve stored months, oldest first. The plan side is the expense
 * flows' amounts as entered: today's euros, held flat into the past. */
export function planVersusActual(
  householdId: number,
  flows: readonly CashFlow[],
  months: readonly ActualMonth[],
): PlanActualRow[] {
  const expenses = flows.filter((f) => f.household_id === householdId && f.kind === "expense");
  return months
    .filter((m) => m.household_id === householdId)
    .sort((a, b) => a.month.localeCompare(b.month))
    .slice(-SHOWN)
    .map((m) => {
      const planCents = expenses
        .filter((f) => runs(f, m.month))
        .reduce((sum, f) => sum + toCents(f.amount_monthly), 0);
      const actualCents = toCents(m.spending);
      return { month: m.month, planCents, actualCents, differenceCents: actualCents - planCents };
    });
}
