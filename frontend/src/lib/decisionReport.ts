/** The decision report's numbers and wording, kept out of the component so a swapped
 * sign, the wrong run or a fabricated value fails a unit test. */
import type { ProjectRequestBody, RetirementRequestBody } from "./api";
import type { MsgKey } from "./i18n";
import { formatEuros, formatPercent } from "./money";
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

export type ReportStatus = "loading" | "failed" | "ready";

/** Whether the report can print: every projection it prints is current. A projection still
 * showing a previous request's numbers (React Query's placeholder) is not ready: it would
 * print figures from before an edit. */
export function reportStatus(
  compared: {
    data?: unknown;
    isError: boolean;
    isPlaceholderData?: boolean;
    isFetching?: boolean;
  }[],
): ReportStatus {
  if (compared.some((q) => q.isError)) return "failed";
  // A refetch under the same key (a saved edit invalidates every projection) keeps the old
  // data without marking it a placeholder, so fetching counts as not ready too.
  if (compared.some((q) => q.data === undefined || q.isPlaceholderData || q.isFetching))
    return "loading";
  return "ready";
}

/** Where an option's tax figures come from: the published tables, the scenario's own, or
 * the tax panel's live edits (which only the early-retirement report carries). */
export type TaxSource = "published" | "scenario" | "edits";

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
  scenario: "plan.report.taxScenario",
  edits: "plan.report.taxEdits",
};

const pct = (v: unknown, fallback: number) => formatPercent(Number(v ?? fallback));
const number = (digits: number) => {
  const f = new Intl.NumberFormat("nl-NL", {
    minimumFractionDigits: digits,
    // Room past the usual digits, so a value just off its default still reads as different.
    maximumFractionDigits: digits + 4,
  });
  return (v: unknown) => f.format(Number(v));
};
const yesNo = (t: T) => (v: unknown) =>
  t(v === false || v === "false" ? "common.no" : "common.yes");
const choice = (t: T, k: string) => (v: unknown) => t(`plan.report.field.${k}.${v}` as MsgKey);

/** The rest of `domain.Assumptions` a scenario can set, in display order, with the
 * engine's default and a formatter in the field's unit. Mirrors the dataclass by hand;
 * a field missing here still prints, under its raw name. */
const MORE_FIELDS = (t: T): [string, unknown, (v: unknown) => string][] => [
  ["coast_return", 0.06, (v) => formatPercent(Number(v))],
  ["coast_target_age", 67, number(0)],
  ["state_pension_growth_months_per_decade", 3, number(0)],
  ["usd_to_eur", 0.851, number(3)],
  ["cash_buffer_mode", "months", choice(t, "cash_buffer_mode")],
  ["cash_buffer_months", 6, number(0)],
  ["cash_buffer_fixed", 0, (v) => formatEuros(Number(v))],
  ["cash_buffer_inflation_linked", true, yesNo(t)],
  ["cash_buffer_deadband", 1.5, number(0)],
  ["cash_sweep_order", "pro_rata", choice(t, "cash_sweep_order")],
];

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
  const more = MORE_FIELDS(t);
  for (const [k] of more) handled.add(k);
  // A field set to its default reads the same as one left unset, so it gets no row.
  const moreRows = more
    .map(([k, fallback, fmt]) =>
      row(t(`plan.report.field.${k}` as MsgKey), (e) => fmt(e[k] ?? fallback)),
    )
    .filter((_, i) => {
      const [k, fallback] = more[i];
      // Raw values, not formatted ones: 0.8505 must not round into the 0.851 default.
      const isDefault = (v: unknown) =>
        v === undefined ||
        (typeof fallback === "number" ? Number(v) === fallback : String(v) === String(fallback));
      return eff.some((e) => !isDefault(e[k]));
    });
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
    ...moreRows,
    // A field with no label here still changes the answer, so it is listed, not hidden;
    // an option that does not set it runs on the server's default.
    ...extra.map((k) =>
      row(k, (e) => (e[k] === undefined ? t("plan.report.default") : String(e[k]))),
    ),
  ];
}

/** The live edits a plan request carries: the tax panel's, and the rest of its overrides,
 * which is the milestone drawer's unsaved preview. */
export function liveEdits(request: { overrides?: object | null }) {
  const { tax, ...preview } = (request.overrides ?? {}) as Record<string, unknown>;
  return {
    tax: Boolean(tax),
    preview: Object.values(preview).some((g) => g != null && Object.keys(g as object).length > 0),
  };
}

/** What the plan column leaves out, so the report can say so. It runs on the same request
 * as the scenario columns, without the tax panel's live edits (which scenario columns never
 * carry, so the difference would mix them in) or the milestone drawer's unsaved preview. */
export function planExclusions(request: { overrides?: object | null }): MsgKey[] {
  const edits = liveEdits(request);
  const notes: MsgKey[] = [];
  if (edits.tax) notes.push("plan.report.taxEditsExcluded");
  if (edits.preview) notes.push("plan.report.previewExcluded");
  return notes;
}

/** Where a request's tax figures come from, for a report that runs on it as it is. */
export function taxSource(request: { overrides?: object | null }): TaxSource {
  return liveEdits(request).tax ? "edits" : "published";
}

/** The two projections behind the early-retirement report, from the request the solver
 * ran on: the plan as it is, and the same plan with work stopping on the date it found.
 * The solver's own fields are dropped, as /api/project refuses a field it does not know. */
export function retirementRequests(
  sent: RetirementRequestBody,
  retireDate: string,
): [ProjectRequestBody, ProjectRequestBody] {
  const {
    person_ids,
    residual_monthly,
    residual_share,
    probability: _p,
    at_date: _a,
    n_runs: _n,
    ...plan
  } = sent;
  return [
    plan,
    { ...plan, retire: { person_ids, residual_monthly, residual_share, at_date: retireDate } },
  ];
}

/** What the early-retirement report needs to know that its two projections do not say. */
export interface RetirementAnswer {
  /** The solver's date, first of the month. */
  retireDate: string;
  /** Share of runs still solvent at the end; absent when the solver returned none. */
  achieved?: number | null;
  /** The target the solver cleared. */
  probability: number;
  runs: number;
  who: string[];
  /** Euros a month, in today's euros when they stop (as `retire_at` reads it). */
  residualMonthly: number;
  /** A share of the income that stops, sent in place of `residualMonthly`. */
  residualShare?: number | null;
  /** The plan's safe withdrawal rate, which sets the FIRE number the FI dates cross. */
  swr: number;
  /** Each projection's FI date on its expected path; null is "not reached". */
  fiPlan?: string | null;
  fiRetired?: string | null;
}

type MonthFormat = (iso?: string | null) => string;

/** The two columns' names: the plan as it is, and the plan with work stopping then. */
export function retirementLabels(t: T, month: MonthFormat, retireDate: string): [string, string] {
  return [
    t("plan.retire.report.planLabel"),
    t("plan.retire.report.retiredLabel").replace("{month}", month(retireDate)),
  ];
}

/** The answer section's rows: the date, its odds against the target, who stops, what they
 * still earn, and the FI date of each column. */
export function retirementRows(
  t: T,
  month: MonthFormat,
  a: RetirementAnswer,
): { label: string; value: string }[] {
  const [planName, retiredName] = retirementLabels(t, month, a.retireDate);
  const fi = t("plan.retire.report.fiDate").replace("{swr}", formatPercent(a.swr));
  const count = new Intl.NumberFormat("nl-NL");
  return [
    { label: t("plan.retire.report.earliest"), value: month(a.retireDate) },
    {
      label: t("plan.retire.report.odds"),
      value: t("plan.retire.report.oddsValue")
        .replace(
          "{count}",
          a.achieved == null ? "–" : count.format(Math.round(a.achieved * a.runs)),
        )
        .replace("{runs}", count.format(a.runs))
        .replace("{achieved}", a.achieved == null ? "–" : formatPercent(a.achieved))
        .replace("{target}", formatPercent(a.probability)),
    },
    { label: t("plan.retire.who"), value: a.who.join(", ") },
    {
      label: t("plan.retire.report.after"),
      value:
        a.residualShare != null && a.residualShare > 0
          ? t("plan.retire.report.afterShare").replace("{pct}", formatPercent(a.residualShare))
          : a.residualMonthly > 0
            ? t("plan.retire.report.afterValue").replace("{amount}", formatEuros(a.residualMonthly))
            : t("plan.retire.report.afterNone"),
    },
    { label: `${fi}, ${planName}`, value: month(a.fiPlan) },
    { label: `${fi}, ${retiredName}`, value: month(a.fiRetired) },
  ];
}

const HOUSEHOLD_LABEL: Record<string, MsgKey> = {
  tax_country: "settings.household.taxCountry",
  fiscal_partners: "settings.household.fiscalPartners",
  life_expectancy_age: "settings.household.lifeExpectancy",
};

/** What a scenario changes beyond its assumptions and tax rates, which have rows of their
 * own: household fields, added milestones by name, and how many cash flows and accounts it
 * patches (a scenario carries their ids, not their names). */
export function optionChanges(
  t: T,
  overrides: {
    household?: Record<string, unknown> | null;
    added_milestones?: Record<string, unknown>[] | null;
    cash_flows?: object | null;
    accounts?: object | null;
    [group: string]: unknown;
  },
): string[] {
  const lines = Object.entries(overrides.household ?? {}).map(([k, v]) => {
    const value = typeof v === "boolean" ? yesNo(t)(v) : String(v);
    return `${HOUSEHOLD_LABEL[k] ? t(HOUSEHOLD_LABEL[k]) : k}: ${value}`;
  });
  const milestones = (overrides.added_milestones ?? []).map((m) => {
    const type = t(`plan.milestones.type.${(m.params as { type?: string })?.type}` as MsgKey);
    return m.label ? `${m.label} (${type})` : type;
  });
  if (milestones.length > 0)
    lines.push(`${t("plan.report.milestonesAdded")}: ${milestones.join(", ")}`);
  const flows = Object.keys(overrides.cash_flows ?? {}).length;
  if (flows > 0) lines.push(`${t("plan.report.cashFlowsChanged")}: ${flows}`);
  const accounts = Object.keys(overrides.accounts ?? {}).length;
  if (accounts > 0) lines.push(`${t("plan.report.accountsChanged")}: ${accounts}`);
  return lines;
}

/** The report's name for the plan column. When the printed plan leaves out what the screen
 * includes (tax-panel edits, a milestone preview), its name says it is a different column. */
export function planLabel(t: T, exclusions: MsgKey[]): string {
  const screen = t("plan.scenarios.baselineLabel");
  return exclusions.length > 0 ? `${screen}, ${t("plan.report.publishedTaxFigures")}` : screen;
}

/** Whether two series are the same plan: retiring someone with no income of their own
 * left on that date changes nothing, and the report says so rather than print twins. */
export function sameSeries(a: Series, b: Series): boolean {
  return (
    a.months.length === b.months.length &&
    a.months.every((m, i) => m === b.months[i] && a.values[i] === b.values[i])
  );
}
