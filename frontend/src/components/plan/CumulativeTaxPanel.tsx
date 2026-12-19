/** Cumulative tax over the plan: the engine already
 * returns tax per year in `tax_paid` — summing and charting it makes the lifetime cost of
 * Box 3 visceral. Frontend-only; the data is already on the deterministic response.
 *
 * In today's euros each year's tax is deflated by the price level of the month its tax
 * year closes, then summed. Transfer tax (a one-off closing cost, not recurring plan tax)
 * is left off the line. */
import {
  Area,
  AreaChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import type { PlanRequestBody, ProjectionResponse } from "../../lib/api";
import { SERIES } from "../../lib/chartColors";
import { useT } from "../../lib/i18n";
import { formatEuros, formatEuroTick, formatPercent } from "../../lib/money";
import { ChartFigure } from "../ChartFigure";
import { CsvButton } from "./CsvButton";
import { TaxExplanationPanel } from "./TaxExplanationPanel";

const WEALTH_TAX = "investment_tax";

export function annualTaxTotal(taxes: ProjectionResponse["tax_paid"], index: number): number {
  return Object.entries(taxes).reduce(
    (sum, [key, values]) => sum + (key === "housing_adjustment" ? -1 : 1) * (values[0][index] ?? 0),
    0,
  );
}

export function CumulativeTaxPanel({
  data,
  grossSwr,
  country,
  request,
  real,
}: {
  data: ProjectionResponse;
  grossSwr: number;
  /** The household's tax country. "Box 3" is the name of a Dutch schedule, so the copy
   * may only say it for NL; every other regime gets the neutral wording. */
  country: string | undefined;
  request: PlanRequestBody;
  real: boolean;
}) {
  const t = useT();
  const nl = country === "NL";
  // Tax years are the years of the simulated months: every label but the last.
  const years = [...new Set(data.months.slice(0, -1).map((m) => Number(m.slice(0, 4))))];
  const keys = Object.keys(data.tax_paid);
  const yearCount = Math.min(years.length, data.tax_paid[keys[0]]?.[0]?.length ?? 0);

  // The price level where each tax year closes: the first month label of the next year.
  const deflator = (year: number) => {
    if (!real) return 1;
    const close = data.months.findIndex((m) => Number(m.slice(0, 4)) > year);
    return data.inflation_factor[close === -1 ? data.months.length - 1 : close] || 1;
  };

  let cumulative = 0;
  let cumulativeBox3 = 0;
  const rows: { year: number; cumulative: number }[] = [];
  for (let i = 0; i < yearCount; i++) {
    const f = deflator(years[i]);
    cumulative += annualTaxTotal(data.tax_paid, i) / f;
    cumulativeBox3 += (data.tax_paid[WEALTH_TAX]?.[0]?.[i] ?? 0) / f;
    rows.push({ year: years[i], cumulative });
  }

  if (rows.length === 0) {
    return (
      <p className="p-4 text-sm text-ink-navy/70 dark:text-paper/60 sm:p-8">
        {t("plan.cumtax.empty")}
      </p>
    );
  }

  // A net total below zero is a refund (Austria's Regelbesteuerungsoption can hand back
  // more KESt than a year charges), whatever country the household ends up in.
  const sentence =
    cumulativeBox3 < 0
      ? t("plan.cumtax.sentenceRefund").replace("{box3}", formatEuros(-cumulativeBox3))
      : t(nl ? "plan.cumtax.sentence" : "plan.cumtax.sentenceOther").replace(
          "{box3}",
          formatEuros(cumulativeBox3),
        );
  const netSwr = data.fire.net_swr;
  const drag = Math.max(0, grossSwr - netSwr);
  const swrSentence = t(nl ? "plan.cumtax.netSwr" : "plan.cumtax.netSwrOther")
    .replace("{net}", formatPercent(netSwr))
    .replace("{drag}", formatPercent(drag))
    .replace("{gross}", formatPercent(grossSwr));

  return (
    <section aria-labelledby="cum-tax-heading" className="space-y-3 p-4 sm:p-8">
      <div className="flex items-center justify-between gap-4">
        <h2
          id="cum-tax-heading"
          className="text-sm uppercase tracking-wide text-ink-navy/70 dark:text-paper/60"
        >
          {t("plan.cumtax.heading")}
        </h2>
        <CsvButton
          filename="belasting-cumulatief.csv"
          columns={[
            { header: "year", values: rows.map((r) => r.year) },
            {
              header: `cumulative_tax_eur_${real ? "real" : "nominal"}`,
              values: rows.map((r) => Math.round(r.cumulative)),
            },
          ]}
        />
      </div>
      <ChartFigure
        label={t("plan.cumtax.heading")}
        basis={real ? "real" : "nominal"}
        summary={[
          `${t("chart.start")} ${rows[0].year} ${formatEuros(rows[0].cumulative)}`,
          `${t("chart.end")} ${rows[rows.length - 1].year} ${formatEuros(rows[rows.length - 1].cumulative)}`,
        ].join(" · ")}
        className="h-64 w-full"
      >
        <ResponsiveContainer width="100%" height="100%">
          <AreaChart data={rows} margin={{ top: 8, right: 8, left: 0, bottom: 8 }}>
            <CartesianGrid strokeOpacity={0.1} vertical={false} />
            <XAxis dataKey="year" tick={{ fontSize: 12 }} stroke="currentColor" minTickGap={32} />
            <YAxis
              tick={{ fontSize: 12 }}
              stroke="currentColor"
              width="auto"
              tickFormatter={formatEuroTick}
            />
            <Tooltip
              formatter={(value) =>
                typeof value === "number" ? formatEuros(value) : String(value)
              }
              labelFormatter={(label) => String(label)}
            />
            <Area
              dataKey="cumulative"
              stroke={SERIES.neutral}
              fill={SERIES.neutral}
              fillOpacity={0.18}
              strokeWidth={2}
              isAnimationActive={false}
            />
          </AreaChart>
        </ResponsiveContainer>
      </ChartFigure>
      <p className="max-w-prose text-sm text-ink-navy/70 dark:text-paper/70">{sentence}</p>
      <p className="max-w-prose border-t border-ink-navy/10 pt-3 text-sm text-ink-navy/70 dark:border-paper/10 dark:text-paper/70">
        {swrSentence}
      </p>
      {nl && (
        <TaxExplanationPanel
          request={request}
          years={data.months
            .slice(0, -1)
            .filter((month) => month.slice(5, 7) === "12")
            .map((month) => Number(month.slice(0, 4)))}
        />
      )}
    </section>
  );
}
