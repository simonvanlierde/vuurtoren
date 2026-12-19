/** BaristaFIRE's residual income, in whichever unit the user thinks in.
 *
 * Three ways to say the same thing: an absolute amount, a share of the salary being
 * given up, or a share of the spending it has to cover. An amount and a share of
 * spending resolve here to euros. A share of salary goes to the server as a share: which
 * income stops depends on the date (an owned AOW that starts later does not), and only
 * the server knows the date it is testing.
 */
export type ResidualUnit = "eur" | "pct_salary" | "pct_expenses";

export function residualFields(
  value: number,
  unit: ResidualUnit,
  expenses: number,
): { residual_monthly: string } | { residual_share: string } {
  const v = Math.max(0, value);
  if (unit === "pct_salary") return { residual_share: String(v / 100) };
  const amount = unit === "eur" ? v : (v * expenses) / 100;
  return { residual_monthly: (Math.round(amount * 100) / 100).toFixed(2) };
}
