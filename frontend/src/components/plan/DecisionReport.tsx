/** One decision on one printed page: the question, the two options, how far apart they end
 * up over time, the assumptions behind it and the limits the model states.
 *
 * It is rendered next to the app, not inside it, and only the print stylesheet shows it
 * (`index.css` hides the app while a report is mounted). So printing or saving as PDF is
 * the browser's own dialog, and nothing leaves the machine to make it. */
import { createPortal } from "react-dom";
import { useMeta } from "../../lib/api";
import { useLocale, useT } from "../../lib/i18n";
import { formatEuros, formatPercent } from "../../lib/money";
import type { usePlanState } from "../../lib/usePlanState";
import { formatMonth } from "./HeadlineStrip";

export interface ReportOption {
  label: string;
  /** Net worth per month in start-date euros, whatever the screen's basis toggle says. */
  realNetWorth: number[];
  fiDate?: string | null;
}

const YEARS_PER_ROW = 10;

/** Every tenth year from the start, and the last month, so the report fits one page. */
export function checkpoints(length: number): number[] {
  const rows: number[] = [];
  for (let i = 0; i < length; i += YEARS_PER_ROW * 12) rows.push(i);
  if (length > 0 && rows.at(-1) !== length - 1) rows.push(length - 1);
  return rows;
}

function signed(value: number): string {
  return `${value > 0 ? "+" : ""}${formatEuros(value)}`;
}

const SECTION_CLS = "mt-4 break-inside-avoid";
const H3_CLS = "font-display text-base";

export function DecisionReport({
  options: [a, b],
  months,
  plan,
}: {
  options: [ReportOption, ReportOption];
  months: string[];
  plan: ReturnType<typeof usePlanState>;
}) {
  const t = useT();
  const [locale] = useLocale();
  const meta = useMeta();
  const limits = meta.data?.limitations ?? [];
  const madeOn = new Intl.DateTimeFormat(locale === "nl" ? "nl-NL" : "en-GB", {
    dateStyle: "long",
  }).format(new Date());
  const assumptions: [string, string][] = [
    [t("plan.report.start"), formatMonth(plan.deferredRequest.start, "—", locale)],
    [t("plan.assumptions.inflation"), formatPercent(plan.inflation)],
    [t("plan.assumptions.swr"), formatPercent(plan.swr)],
    [t("plan.assumptions.houseAppreciation"), formatPercent(plan.houseAppreciation)],
    [
      t("plan.assumptions.guardrail"),
      plan.guardrail
        ? t("plan.report.guardrailOn")
            .replace("{cut}", formatPercent(plan.guardrailCut))
            .replace("{band}", formatPercent(plan.guardrailBand))
        : t("plan.report.guardrailOff"),
    ],
    [t("plan.report.returns"), t("plan.report.returnsValue")],
    [
      t("plan.report.taxFigures"),
      plan.hasEdits ? t("plan.report.taxEdited") : t("plan.report.taxPublished"),
    ],
  ];

  return createPortal(
    <article
      aria-labelledby="decision-report-title"
      className="decision-report hidden bg-white text-xs text-black print:block"
    >
      <header className="flex items-baseline justify-between gap-4 border-b border-black/30 pb-2">
        <h1 id="decision-report-title" className="font-display text-xl">
          {t("plan.report.title")}
        </h1>
        <p>{t("plan.report.madeOn").replace("{date}", madeOn)}</p>
      </header>

      <h2 className="font-display mt-3 text-xl">
        {t("plan.report.question").replace("{a}", a.label).replace("{b}", b.label)}
      </h2>

      <section className={SECTION_CLS}>
        <h3 className={H3_CLS}>{t("plan.report.options")}</h3>
        <dl className="mt-1 grid grid-cols-[auto_1fr] gap-x-6 gap-y-1">
          {[a, b].map((o) => (
            <div key={o.label} className="contents">
              <dt>{o.label}</dt>
              <dd className="tabular-nums">
                {t("plan.scenarios.table.fiDate")}:{" "}
                {formatMonth(o.fiDate, t("plan.notReached"), locale)}
              </dd>
            </div>
          ))}
        </dl>
      </section>

      <section className={SECTION_CLS}>
        <h3 className={H3_CLS}>{t("plan.report.outcome")}</h3>
        <p className="text-xs">{t("chart.basis.real")}</p>
        <table className="mt-1 w-full border-collapse tabular-nums">
          <thead>
            <tr className="border-b border-black/30 text-left">
              <th scope="col" className="py-1 font-medium">
                {t("plan.report.year")}
              </th>
              <th scope="col" className="py-1 text-right font-medium">
                {a.label}
              </th>
              <th scope="col" className="py-1 text-right font-medium">
                {b.label}
              </th>
              <th scope="col" className="py-1 text-right font-medium">
                {t("plan.report.difference")}
              </th>
            </tr>
          </thead>
          <tbody>
            {checkpoints(months.length).map((i) => {
              const va = a.realNetWorth[i] ?? 0;
              const vb = b.realNetWorth[i] ?? 0;
              return (
                <tr key={months[i]} className="border-b border-black/10">
                  <th scope="row" className="text-left font-normal">
                    {months[i].slice(0, 4)}
                  </th>
                  <td className="text-right">{formatEuros(va)}</td>
                  <td className="text-right">{formatEuros(vb)}</td>
                  <td className="text-right">{signed(vb - va)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
        <p className="mt-1 text-xs">
          {t("plan.report.differenceNote").replace("{a}", a.label).replace("{b}", b.label)}
        </p>
      </section>

      <section className={SECTION_CLS}>
        <h3 className={H3_CLS}>{t("plan.report.assumptions")}</h3>
        <dl className="mt-1 grid grid-cols-[auto_1fr_auto_1fr] gap-x-6 gap-y-1">
          {assumptions.map(([label, value]) => (
            <div key={label} className="contents">
              <dt>{label}</dt>
              <dd className="tabular-nums">{value}</dd>
            </div>
          ))}
        </dl>
      </section>

      {limits.length > 0 && (
        <section className="mt-4">
          <h3 className={H3_CLS}>{t("plan.report.limits")}</h3>
          <ul className="mt-1 list-disc columns-2 gap-6 pl-4 text-[0.625rem] leading-snug">
            {limits.map((lim) => (
              <li key={lim.en} className="mb-1 break-inside-avoid">
                {locale === "nl" ? lim.nl : lim.en} ({t(`plan.limits.${lim.direction}` as const)})
              </li>
            ))}
          </ul>
        </section>
      )}
    </article>,
    document.body,
  );
}
