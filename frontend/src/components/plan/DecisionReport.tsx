/** One decision on one printed page: the question, the two options, how far apart they end
 * up over time, the assumptions behind it and the limits the model states. Two decisions
 * print this way: a scenario comparison (`DecisionReport`) and the early-retirement date
 * (`RetirementReport`); they share the page, the table and the assumption list.
 *
 * It is rendered next to the app, not inside it, and only the print stylesheet shows it
 * (`index.css` hides the app while a report is mounted). So printing or saving as PDF is
 * the browser's own dialog, and nothing leaves the machine to make it. */
import type { ReactNode } from "react";
import { createPortal } from "react-dom";
import { useMeta } from "../../lib/api";
import {
  type AssumptionRow,
  assumptionRows,
  type ReportAssumptions,
  type RetirementAnswer,
  reportRows,
  retirementLabels,
  retirementRows,
  type Series,
  sameSeries,
  type TaxSource,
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

/** The printed page: title and date made, the question, the decision's own sections, and
 * the limits the plan states. Portalled next to the app, so only print shows it. */
function ReportPage({ question, children }: { question: string; children: ReactNode }) {
  const t = useT();
  const [locale] = useLocale();
  const meta = useMeta();
  const limits = meta.data?.limitations ?? [];
  // en-US, as formatMonth uses for every other date in the app.
  const madeOn = new Intl.DateTimeFormat(locale === "nl" ? "nl-NL" : "en-US", {
    dateStyle: "long",
  }).format(new Date());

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

      <h2 className="font-display mt-3 text-xl break-words">{question}</h2>

      {children}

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

/** Net worth every ten years in today's euros, side by side, with b minus a. */
function OutcomeTable({
  a,
  b,
  labelA,
  labelB,
  note,
}: {
  a: Series;
  b: Series;
  labelA: string;
  labelB: string;
  /** Printed under the table, before the difference note. */
  note?: string;
}) {
  const t = useT();
  const [locale] = useLocale();
  const rows = reportRows(a, b);
  const shorter =
    a.months.length === b.months.length
      ? undefined
      : a.months.length < b.months.length
        ? { label: labelA, end: a.months.at(-1) }
        : { label: labelB, end: b.months.at(-1) };

  return (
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
        {note && `${note} `}
        {t("plan.report.differenceNote").replace("{a}", labelA).replace("{b}", labelB)}
        {shorter &&
          ` ${t("plan.report.horizonNote")
            .replace("{label}", shorter.label)
            .replace("{month}", formatMonth(shorter.end, "—", locale))}`}
      </p>
    </section>
  );
}

/** The assumptions behind both columns: a value they share once, one they differ on per column. */
function AssumptionList({
  rows,
  labelA,
  labelB,
}: {
  rows: AssumptionRow[];
  labelA: string;
  labelB: string;
}) {
  const t = useT();
  return (
    <section className={SECTION_CLS}>
      <h3 className={H3_CLS}>{t("plan.report.assumptions")}</h3>
      <dl className="mt-1 grid grid-cols-[auto_1fr] gap-x-6 gap-y-1">
        {rows.map((row) => (
          <div key={row.label} className="contents">
            <dt className="break-words">{row.label}</dt>
            <dd className="tabular-nums">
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
  );
}

/** The start month, the request's assumptions and how returns are set: the rows every
 * report's assumption list carries. */
function useAssumptionRows(
  start: string,
  assumptions: Record<string, unknown>,
  options: [ReportAssumptions, ReportAssumptions],
): AssumptionRow[] {
  const t = useT();
  const [locale] = useLocale();
  const startMonth = formatMonth(start, "—", locale);
  const returns = t("plan.report.returnsValue");
  return [
    { label: t("plan.report.start"), a: startMonth, b: startMonth },
    ...assumptionRows(t, assumptions, options),
    { label: t("plan.report.returns"), a: returns, b: returns },
  ];
}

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
  const [labelA, labelB] = uniqueLabels(a.label, b.label);
  const assumptionList = useAssumptionRows(start, assumptions, [a, b]);

  return (
    <ReportPage question={t("plan.report.question").replace("{a}", labelA).replace("{b}", labelB)}>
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

      <OutcomeTable a={a.series} b={b.series} labelA={labelA} labelB={labelB} />
      <AssumptionList rows={assumptionList} labelA={labelA} labelB={labelB} />
    </ReportPage>
  );
}

/** "When can we stop working?": the solver's earliest date and what it assumes, then the
 * plan as it is against the plan with work stopping on that date. Both columns run on the
 * request the solver ran on, so they share every assumption. */
export function RetirementReport({
  answer,
  plan,
  retired,
  start,
  assumptions,
  tax,
  preview,
}: {
  answer: RetirementAnswer;
  /** Run 0 of each projection in start-date euros. */
  plan: Series;
  retired: Series;
  start: string;
  assumptions: Record<string, unknown>;
  tax: TaxSource;
  /** The request carried the milestone drawer's unsaved preview. */
  preview: boolean;
}) {
  const t = useT();
  const [locale] = useLocale();
  const month = (iso?: string | null) => formatMonth(iso, t("plan.notReached"), locale);
  const [labelA, labelB] = retirementLabels(t, month, answer.retireDate);
  const option = { assumptions: {}, tax };
  const assumptionList = useAssumptionRows(start, assumptions, [option, option]);

  return (
    <ReportPage question={t("plan.retire.report.question")}>
      <section className={SECTION_CLS}>
        <h3 className={H3_CLS}>{t("plan.retire.report.answer")}</h3>
        <dl className="mt-1 grid grid-cols-[auto_1fr] gap-x-6 gap-y-1">
          {retirementRows(t, month, answer).map((row) => (
            <div key={row.label} className="contents">
              <dt className="break-words">{row.label}</dt>
              <dd className="break-words tabular-nums">{row.value}</dd>
            </div>
          ))}
        </dl>
        <p className="mt-1">
          {t("plan.retire.report.fiNote")} {t("plan.retire.report.asRun")}
          {preview && ` ${t("plan.report.previewIncluded")}`}
        </p>
        {sameSeries(plan, retired) && (
          <p className="mt-1 font-medium">{t("plan.retire.report.unchanged")}</p>
        )}
      </section>

      <OutcomeTable
        a={plan}
        b={retired}
        labelA={labelA}
        labelB={labelB}
        note={t("plan.retire.report.tableNote")}
      />
      <AssumptionList rows={assumptionList} labelA={labelA} labelB={labelB} />
    </ReportPage>
  );
}
