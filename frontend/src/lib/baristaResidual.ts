/** BaristaFIRE's residual income, in whichever unit the user thinks in.
 *
 * Three ways to say the same thing: an absolute amount, a share of the salary being
 * given up, or a share of the spending it has to cover. An amount and a share of
 * spending resolve here to euros. A share of salary goes to the server as a share: which
 * income stops depends on the date (an owned AOW that starts later does not), and only
 * the server knows the date it is testing.
 */
export type ResidualUnit = "eur" | "pct_salary" | "pct_expenses";

/** The input's bounds per unit. A percentage is at most 100: the server refuses a share
 * above 1, and spending more than all of it is not a residual. */
export const RESIDUAL_INPUT: Record<ResidualUnit, { min: number; max?: number; step: number }> = {
  eur: { min: 0, step: 50 },
  pct_salary: { min: 0, max: 100, step: 5 },
  pct_expenses: { min: 0, max: 100, step: 5 },
};

/** `value` within the unit's bounds: what the request carries, and so what the box shows. */
export function clampResidual(value: number, unit: ResidualUnit): number {
  const { min, max = Number.POSITIVE_INFINITY } = RESIDUAL_INPUT[unit];
  return Math.min(max, Math.max(min, value));
}

export function residualFields(
  value: number,
  unit: ResidualUnit,
  expenses: number,
): { residual_monthly: string } | { residual_share: string } {
  const v = clampResidual(value, unit);
  if (unit === "pct_salary") return { residual_share: String(v / 100) };
  const amount = unit === "eur" ? v : (v * expenses) / 100;
  return { residual_monthly: (Math.round(amount * 100) / 100).toFixed(2) };
}
