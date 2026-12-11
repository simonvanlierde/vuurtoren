/**
 * Aggregates the engine's monthly flow totals into calendar-year
 * totals. A 65-year horizon is ~780 monthly bars — unreadable as a chart; grouping by
 * year gets it down to a few dozen.
 */

export interface MonthlyFlowTotals {
  income: number[];
  expenses: number[];
  contributions: number[];
  housing: number[];
}

export interface YearlyFlowTotals {
  year: number;
  incomeCents: number;
  expensesCents: number;
  contributionsCents: number;
  housingCents: number;
  /** Projection months that fall in this year: 12 except at the two ends, where fewer
   * months mean a partial year. */
  months: number;
}

/**
 * `months[i]` is an ISO date, `flowTotals` fields hold euros per month. Index 0 is the
 * opening position and is skipped. Every later label is the start of the month *after*
 * the one it records, so a 1 January label closes December of the year before (the
 * engine's `closing_year`). Sums land in whole cents so
 * repeated euro addition across a 65-year horizon never drifts the way float
 * accumulation would.
 */
export function aggregateFlowsByYear(
  months: readonly string[],
  flowTotals: MonthlyFlowTotals,
): YearlyFlowTotals[] {
  const byYear = new Map<number, YearlyFlowTotals>();
  months.forEach((month, i) => {
    if (i === 0) return;
    const year = Number(month.slice(0, 4)) - (month.slice(5, 7) === "01" ? 1 : 0);
    const entry: YearlyFlowTotals = byYear.get(year) ?? {
      year,
      incomeCents: 0,
      expensesCents: 0,
      contributionsCents: 0,
      housingCents: 0,
      months: 0,
    };
    entry.months += 1;
    entry.incomeCents += Math.round(flowTotals.income[i] * 100);
    entry.expensesCents += Math.round(flowTotals.expenses[i] * 100);
    entry.contributionsCents += Math.round(flowTotals.contributions[i] * 100);
    entry.housingCents += Math.round(flowTotals.housing[i] * 100);
    byYear.set(year, entry);
  });
  return [...byYear.values()].sort((a, b) => a.year - b.year);
}

/** A year the horizon covers only part of: the start year and the final one. */
export function isPartialYear(y: Pick<YearlyFlowTotals, "months">): boolean {
  return y.months < 12;
}

/** The year as a chart label: `partialTemplate` ("{year} ({months} of 12 months)") fills
 * in for a partial year, so its smaller total does not read as less money per month. */
export function yearLabel(
  y: Pick<YearlyFlowTotals, "year" | "months">,
  partialTemplate: string,
): string {
  return isPartialYear(y)
    ? partialTemplate.replace("{year}", String(y.year)).replace("{months}", String(y.months))
    : String(y.year);
}
