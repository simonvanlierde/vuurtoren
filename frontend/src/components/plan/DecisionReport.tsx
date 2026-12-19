/** One decision on one printed page: the question, the two options, how far apart they end
 * up over time, the assumptions behind it and the limits the model states.
 *
 * It is rendered next to the app, not inside it, and only the print stylesheet shows it
 * (`index.css` hides the app while a report is mounted). So printing or saving as PDF is
 * the browser's own dialog, and nothing leaves the machine to make it. */
import { createPortal } from "react-dom";
import { useMeta } from "../../lib/api";
import {
  assumptionRows,
  type ReportAssumptions,
  reportRows,
  type Series,
  uniqueLabels,
} from "../../lib/decisionReport";
import { type MsgKey, useLocale, useT } from "../../lib/i18n";
import { formatEuros } from "../../lib/money";
import { formatMonth } from "./HeadlineStrip";

export interface ReportOption extends ReportAssumptions {
  /** Stable per column (the scenario id), so two options with one name keep their own row. */
  key: string;
  label: string;
  /** Run 0 in start-date euros, whatever the screen's basis toggle says. */
  series: Series;
  fiDate?: string | null;
  /** What the option changes beyond assumptions and tax (`optionChanges`). */
  changes: string[];
}

const SECTION_CLS = "mt-4 break-inside-avoid";
const H3_CLS = "font-display text-base";
const money = (v?: number) => (v === undefined ? "–" : formatEuros(v));
const signed = (v?: number) => (v === undefined ? "–" : `${v > 0 ? "+" : ""}${formatEuros(v)}`);

export function DecisionReport({
  options: [a, b],
  start,
  assumptions,
  notes,
}: {
  options: [ReportOption, ReportOption];
  /** The plan request's start month and assumptions: the ones the numbers came from. */
  start: string;
  assumptions: Record<string, unknown>;
  /** What the comparison leaves out of the plan (`planExclusions`). */
  notes: MsgKey[];
}) {
  const t = useT();
  const [locale] = useLocale();
  const meta = useMeta();
  const limits = meta.data?.limitations ?? [];
  const [labelA, labelB] = uniqueLabels(a.label, b.label);
  // en-US, as formatMonth uses for every other date in the app.
  const madeOn = new Intl.DateTimeFormat(locale === "nl" ? "nl-NL" : "en-US", {
    dateStyle: "long",
  }).format(new Date());
  const rows = reportRows(a.series, b.series);
  const shorter =
    a.series.months.length === b.series.months.length
      ? undefined
      : a.series.months.length < b.series.months.length
        ? { label: labelA, end: a.series.months.at(-1) }
        : { label: labelB, end: b.series.months.at(-1) };
  const assumptionList = assumptionRows(t, assumptions, [a, b]);
  const startMonth = formatMonth(start, "—", locale);
  const returns = t("plan.report.returnsValue");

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

      <h2 className="font-display mt-3 text-xl break-words">
        {t("plan.report.question").replace("{a}", labelA).replace("{b}", labelB)}
      </h2>

      <section className={SECTION_CLS}>
        <h3 className={H3_CLS}>{t("plan.report.options")}</h3>
        <dl className="mt-1 grid grid-cols-[auto_1fr] gap-x-6 gap-y-1">
          {[
            { o: a, label: labelA },
            { o: b, label: labelB },
          ].map(({ o, label }) => (
            <div key={o.key} className="contents">
              <dt className="break-words">{label}</dt>
              <dd className="break-words tabular-nums">
                {[
                  `${t("plan.scenarios.table.fiDate")}: ${formatMonth(o.fiDate, t("plan.notReached"), locale)}`,
                  ...o.changes,
                ].join(" · ")}
              </dd>
            </div>
          ))}
        </dl>
      </section>

      {notes.map((n) => (
        <p key={n} className="mt-1">
          {t(n)}
        </p>
      ))}

      <section className={SECTION_CLS}>
        <h3 className={H3_CLS}>{t("plan.report.outcome")}</h3>
        <p className="text-xs">{t("chart.basis.real")}</p>
        <table className="mt-1 w-full border-collapse tabular-nums">
          <thead>
            <tr className="border-b border-black/30 text-left">
              <th scope="col" className="font-medium">
                {t("plan.report.year")}
              </th>
              <th scope="col" className="text-right font-medium break-words">
                {labelA}
              </th>
              <th scope="col" className="text-right font-medium break-words">
                {labelB}
              </th>
              <th scope="col" className="text-right font-medium">
                {t("plan.report.difference")}
              </th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.date} className="border-b border-black/10">
                <th scope="row" className="text-left font-normal">
                  {/* The last row is the horizon's final month, which can share a year with
                      the row before it; its month says which point it is. */}
                  {r.last ? formatMonth(r.date, "—", locale) : r.date.slice(0, 4)}
                </th>
                <td className="text-right">{money(r.a)}</td>
                <td className="text-right">{money(r.b)}</td>
                <td className="text-right">{signed(r.diff)}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <p className="mt-1 text-xs">
          {t("plan.report.differenceNote").replace("{a}", labelA).replace("{b}", labelB)}
          {shorter &&
            ` ${t("plan.report.horizonNote")
              .replace("{label}", shorter.label)
              .replace("{month}", formatMonth(shorter.end, "—", locale))}`}
        </p>
      </section>

      <section className={SECTION_CLS}>
        <h3 className={H3_CLS}>{t("plan.report.assumptions")}</h3>
        <dl className="mt-1 grid grid-cols-[auto_1fr] gap-x-6 gap-y-1">
          {[
            { label: t("plan.report.start"), a: startMonth, b: startMonth },
            ...assumptionList,
            { label: t("plan.report.returns"), a: returns, b: returns },
          ].map((row) => (
            <div key={row.label} className="contents">
              <dt className="break-words">{row.label}</dt>
              <dd className="tabular-nums">
                {/* A value both options share is printed once; one they differ on, per option. */}
                {row.a === row.b ? (
                  row.a
                ) : (
                  <>
                    {labelA}: {row.a}
                    <br />
                    {labelB}: {row.b}
                  </>
                )}
              </dd>
            </div>
          ))}
        </dl>
      </section>

      {/* The one section allowed to run onto a second page: a long list of limits must not
          push the whole section off the first. Its heading stays with its first items. */}
      {limits.length > 0 && (
        <section className="mt-4">
          <h3 className={`${H3_CLS} break-after-avoid`}>{t("plan.report.limits")}</h3>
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
