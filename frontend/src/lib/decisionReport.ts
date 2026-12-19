/** The decision report's numbers and wording, kept out of the component so a swapped
 * sign, the wrong run or a fabricated value fails a unit test. */
import type { MsgKey } from "./i18n";
import { formatPercent } from "./money";
import { toReal } from "./realTerms";
import {
  DEFAULT_GUARDRAIL_BAND,
  DEFAULT_GUARDRAIL_CUT,
  DEFAULT_HOUSE_APPRECIATION,
  DEFAULT_INFLATION,
  DEFAULT_SWR,
} from "./usePlanState";

type T = (key: MsgKey) => string;

/** A net worth series in start-date euros, with the months it covers. */
export interface Series {
  months: readonly string[];
  values: readonly number[];
}

/** Run 0 of a projection, deflated: the report is in today's euros whatever the screen shows. */
export function realRun0(p: {
  months: readonly string[];
  net_worth: readonly (readonly number[])[];
  inflation_factor: readonly number[];
}): Series {
  return { months: p.months, values: toReal(p.net_worth[0] ?? [], p.inflation_factor) };
}

const YEARS_PER_ROW = 10;

/** Every tenth year from the start, and the last month, so the report fits one page. */
export function checkpoints(length: number): number[] {
  const rows: number[] = [];
  for (let i = 0; i < length; i += YEARS_PER_ROW * 12) rows.push(i);
  if (length > 0 && rows.at(-1) !== length - 1) rows.push(length - 1);
  return rows;
}

export interface ReportRow {
  date: string;
  last: boolean;
  a?: number;
  b?: number;
  /** b minus a; absent when either side has no value. */
  diff?: number;
}

const valueAt = (s: Series, i: number, date: string): number | undefined => {
  const v = s.months[i] === date ? s.values[i] : undefined;
  return v !== undefined && Number.isFinite(v) ? v : undefined;
};

/** The table rows, up to the shorter of the two horizons. Both projections start in the same
 * month, but a value is only paired with the other side's value for that same month. */
export function reportRows(a: Series, b: Series): ReportRow[] {
  const n = Math.min(a.months.length, b.months.length);
  const indices = checkpoints(n);
  return indices.map((i, k) => {
    const date = a.months[i];
    const va = valueAt(a, i, date);
    const vb = valueAt(b, i, date);
    return {
      date,
      last: k === indices.length - 1,
      a: va,
      b: vb,
      diff: va !== undefined && vb !== undefined ? vb - va : undefined,
    };
  });
}

/** Two options with one name still need telling apart on paper. */
export function uniqueLabels(a: string, b: string): [string, string] {
  return a === b ? [`${a} (A)`, `${b} (B)`] : [a, b];
}

export type ReportStatus = "pick" | "loading" | "failed" | "ready";

/** Whether the report can print. A projection still showing a previous request's numbers
 * (React Query's placeholder) is not ready: it would print figures from before an edit. */
export function reportStatus(
  selectedCount: number,
  compared: { data?: unknown; isError: boolean; isPlaceholderData?: boolean }[],
): ReportStatus {
  if (selectedCount < 1 || selectedCount > 2) return "pick";
  if (compared.some((q) => q.isError)) return "failed";
  if (compared.some((q) => q.data === undefined || q.isPlaceholderData)) return "loading";
  return "ready";
}

/** Where an option's tax figures come from: the published tables, the live tax panel
 * (the plan column only: scenario columns never carry live edits), or the scenario. */
export type TaxSource = "published" | "panel" | "scenario";

export interface ReportAssumptions {
  /** The scenario's own `overrides.assumptions`; empty for the plan itself. */
  assumptions: Record<string, unknown>;
  tax: TaxSource;
}

export interface AssumptionRow {
  label: string;
  a: string;
  b: string;
}

const TAX_KEY: Record<TaxSource, MsgKey> = {
  published: "plan.report.taxPublished",
  panel: "plan.report.taxEdited",
  scenario: "plan.report.taxScenario",
};

const pct = (v: unknown, fallback: number) => formatPercent(Number(v ?? fallback));

/** One row per assumption, each option's effective value: the plan request's assumptions
 * with the scenario's own laid over them, as the engine applies them. */
export function assumptionRows(
  t: T,
  base: Record<string, unknown>,
  options: [ReportAssumptions, ReportAssumptions],
): AssumptionRow[] {
  const eff = options.map((o) => ({ ...base, ...o.assumptions }));
  const row = (label: string, f: (e: Record<string, unknown>, i: number) => string) => ({
    label,
    a: f(eff[0], 0),
    b: f(eff[1], 1),
  });
  const handled = new Set([
    "inflation",
    "swr",
    "house_appreciation",
    "spending_rule",
    "guardrail_band",
    "guardrail_cut",
    "index_tax_allowances",
  ]);
  const extra = [...new Set(options.flatMap((o) => Object.keys(o.assumptions)))]
    .filter((k) => !handled.has(k))
    .sort();
  return [
    row(t("plan.assumptions.inflation"), (e) => pct(e.inflation, DEFAULT_INFLATION)),
    row(t("plan.assumptions.swr"), (e) => pct(e.swr, DEFAULT_SWR)),
    row(t("plan.assumptions.houseAppreciation"), (e) =>
      pct(e.house_appreciation, DEFAULT_HOUSE_APPRECIATION),
    ),
    row(t("plan.assumptions.guardrail"), (e) =>
      e.spending_rule === "guardrail"
        ? t("plan.report.guardrailOn")
            .replace("{cut}", pct(e.guardrail_cut, DEFAULT_GUARDRAIL_CUT))
            .replace("{band}", pct(e.guardrail_band, DEFAULT_GUARDRAIL_BAND))
        : t("plan.report.guardrailOff"),
    ),
    row(t("plan.report.taxFigures"), (e, i) => {
      const source = t(TAX_KEY[options[i].tax]);
      return e.index_tax_allowances === false
        ? `${source}, ${t("plan.report.allowancesFrozen")}`
        : source;
    }),
    // A field with no label here still changes the answer, so it is listed, not hidden;
    // an option that does not set it runs on the server's default.
    ...extra.map((k) =>
      row(k, (e) => (e[k] === undefined ? t("plan.report.default") : String(e[k]))),
    ),
  ];
}
