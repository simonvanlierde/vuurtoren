/**
 * Pure helpers for the scenario-comparison view: overlay-row
 * shaping, the user-edited-rate marker rule, and the standard tax-assumption
 * scenario templates. Net worth arrives from `/api/project` as plain euro floats,
 * so this stays a straight pivot with no cents/Decimal handling.
 */
import {
  type Account,
  type InlineOverrides,
  OWNER_TAXED_TREATMENTS,
  type Person,
  type ScenarioCreate,
  type TaxOverrides,
} from "./api";
import { LINE_COLORS } from "./chartColors";
import { monthsAfter } from "./dates";
import type { MsgKey } from "./i18n";
import { toCents } from "./money";

/** One (colour, dash) per overlay line, so scenarios stay distinguishable without
 * colour (no colour-only encoding). Sea green for growth, ink navy,
 * brick — never beacon amber, which belongs to the beam alone. */
export const LINE_ENCODINGS = [
  { color: LINE_COLORS.baseline, dash: undefined }, // baseline — ink/paper, solid
  { color: LINE_COLORS.green, dash: undefined }, // sea green, solid
  { color: LINE_COLORS.brick, dash: "6 3" }, // brick, dashed
  { color: LINE_COLORS.baseline, dash: "1 4" }, // ink/paper, dotted
  { color: LINE_COLORS.green, dash: "8 3 2 3" }, // sea green, dash-dot
] as const;

/** True when a scenario hand-sets at least one tax rate: such a scenario
 * carries the marker everywhere its consequences show. An override that only touches
 * `assumptions` (e.g. frozen allowances) is NOT a user-edited *rate* and stays plain. */
export function hasUserTaxOverride(overrides: InlineOverrides): boolean {
  const tax = overrides.tax;
  if (!tax) return false;
  return Object.values(tax).some((byYear) =>
    Object.values(byYear).some((fields) => Object.keys(fields).length > 0),
  );
}

/** False for a saved scenario that overrides nothing, such as the seeded "Baseline": it
 * projects the same line as the baseline, so there is nothing to compare it with. */
export function changesSomething(overrides: InlineOverrides): boolean {
  return Object.values(overrides).some(
    (group) => group != null && (typeof group !== "object" || Object.keys(group).length > 0),
  );
}

export interface OverlayColumn {
  key: string;
  netWorth: readonly number[];
}

export type OverlayRow = { date: string } & Record<string, number | string | null>;

/** Pivot each column's run-0 net-worth series into one row per month for Recharts.
 * A missing point becomes `null` so the line breaks rather than dropping to zero. */
export function buildOverlayRows(
  months: readonly string[],
  columns: readonly OverlayColumn[],
): OverlayRow[] {
  return months.map((date, i) => {
    const row: OverlayRow = { date };
    for (const c of columns) row[c.key] = c.netWorth[i] ?? null;
    return row;
  });
}

// A permanent regime change must bite every projected year, not just one:
// the engine resolves tax per calendar year with no carry-forward, so a single-year
// override would silently no-op. Cover the whole plausible horizon.
const HORIZON_END_YEAR = 2100;

/** The data-independent tax-assumption scenarios. "WWR from 2028"
 * is the baseline (no override), so it is not created here. Values are strings — the
 * API parses them to `Decimal`, never through a float. */
export interface RentVsBuyInput {
  householdId: number;
  /** Which EXPENSE cash flow is the rent — the one thing the form must ask. */
  rentFlowId: number;
  rentAmount: number;
  nicerRentAmount: number;
  /** First of the purchase month, ISO. */
  buyDate: string;
  priceA: number;
  priceB: number;
  mortgageA: number;
  annualRate: number;
}

/** First of the month before `iso` — rent must stop before the mortgage starts,
 * and `CashFlow.end_date` is inclusive. */
function monthBefore(iso: string): string {
  const [y, m] = iso.split("-").map(Number);
  const prev = m === 1 ? [y - 1, 12] : [y, m - 1];
  return `${prev[0]}-${String(prev[1]).padStart(2, "0")}-01`;
}

const asMoney = (euros: number): string => euros.toFixed(2);

/** The rent-vs-buy seed set — the question this app exists to answer.
 * Two renting scenarios patch the rent flow; two buying scenarios end the rent the
 * month before a BuyProperty milestone fires. All numbers travel as Decimal strings. */
export function rentVsBuyScenarios(input: RentVsBuyInput): ScenarioCreate[] {
  const rentEnd = monthBefore(input.buyDate);
  const buy = (price: number, mortgage: number): ScenarioCreate => ({
    household_id: input.householdId,
    name: `Buy €${Math.round(price / 1000)}k`,
    overrides: {
      cash_flows: { [input.rentFlowId]: { end_date: rentEnd } },
      added_milestones: [
        {
          // Synthetic id: this milestone exists only inside the scenario diff.
          id: -1,
          household_id: input.householdId,
          label: `Buy €${Math.round(price / 1000)}k`,
          on_date: input.buyDate,
          params: {
            type: "buy_property",
            price: String(price),
            mortgage: String(mortgage),
            annual_rate: String(input.annualRate),
          },
        },
      ],
    },
  });
  const rent = (name: string, amount: number): ScenarioCreate => ({
    household_id: input.householdId,
    name,
    overrides: {
      cash_flows: { [input.rentFlowId]: { amount_monthly: asMoney(amount) } },
    },
  });
  // NOTE: the dearer purchase keeps the same down payment (price − mortgage),
  // a per-scenario mortgage field if that rule ever misleads.
  const downPayment = input.priceA - input.mortgageA;
  return [
    rent(`Stay renting €${input.rentAmount}`, input.rentAmount),
    rent(`Rent nicer €${input.nicerRentAmount}`, input.nicerRentAmount),
    buy(input.priceA, input.mortgageA),
    buy(input.priceB, input.priceB - downPayment),
  ];
}

/** One life-event preset: what fraction of the baseline income survives the shock.
 * `fraction: 0` is a sabbatical (no income), `0.7` is WW-shaped. Deliberately a plain
 * number and not a modelled benefit: this is an income-shock preset,
 * not WIA/AOV law, and the same mechanism serves all three life events. */
export interface IncomeShockPreset {
  key: string;
  label: string;
  fraction: number;
}

export interface IncomeShockInput {
  householdId: number;
  /** Which INCOME cash flow takes the hit — the one thing the form must ask. */
  incomeFlowId: number;
  /** What that flow pays today; the restore milestone puts it back to exactly this. */
  baselineMonthly: number;
  /** First of the month the shock starts, ISO. */
  startDate: string;
  /** How long it lasts. `null` is permanent — no restore milestone at all. */
  months: number | null;
  presets: IncomeShockPreset[];
}

/** Sabbatical / job loss / disability as one mechanism: drop an income
 * flow at a date, put it back N months later. Two `income_change` milestones per
 * scenario — no engine change, and the three life events differ only in how much
 * income survives and for how long.
 *
 * A permanent shock (`months: null`) emits no restore milestone rather than a distant
 * one: "recovers in 2099" and "never recovers" are different claims.
 */
export function incomeShockScenarios(input: IncomeShockInput): ScenarioCreate[] {
  const change = (id: number, onDate: string, amount: number) => ({
    // Synthetic negative id: this milestone exists only inside the scenario diff.
    id,
    household_id: input.householdId,
    label: onDate,
    on_date: onDate,
    params: {
      type: "income_change",
      cash_flow_id: input.incomeFlowId,
      new_amount_monthly: asMoney(amount),
    },
  });
  return input.presets.map((preset) => ({
    household_id: input.householdId,
    name: preset.label,
    overrides: {
      added_milestones: [
        change(-1, input.startDate, input.baselineMonthly * preset.fraction),
        ...(input.months === null
          ? []
          : [change(-2, monthsAfter(input.startDate, input.months), input.baselineMonthly)]),
      ],
    },
  }));
}

export interface RetirementSmileInput {
  householdId: number;
  /** Which EXPENSE flow declines — usually the general living-expenses line. */
  expenseFlowId: number;
  baselineMonthly: number;
  /** First of the month the decline starts from; the first step lands a year later. */
  startDate: string;
  /** Real decline per year, in percent. 2 is Bernicke-shaped. */
  annualDeclinePct: number;
  /** How many yearly steps before it flattens. Spending tails off, it does not vanish. */
  years: number;
}

/** The retirement smile: real spending drifts down through the active
 * retirement years, then flattens. One `expense_change` milestone per year.
 *
 * Nominal amounts, real decline: a milestone's new amount is quoted in the euros of its
 * own change month and an inflation-linked flow re-bases there, so stepping
 * to `baseline × 0.98ⁿ` *is* a 2%/yr real cut rather than a nominal one.
 *
 * NL-specific and deliberate: healthcare costs are a flat budget line here, so the smile
 * is a decline that flattens, not the US curve that turns back up.
 */
export function retirementSmileScenario(input: RetirementSmileInput): ScenarioCreate {
  const factor = 1 - input.annualDeclinePct / 100;
  const steps = factor === 1 ? 0 : input.years;
  return {
    household_id: input.householdId,
    name: `Retirement smile −${input.annualDeclinePct}%/yr`,
    overrides: {
      added_milestones: Array.from({ length: steps }, (_, i) => {
        const onDate = monthsAfter(input.startDate, 12 * (i + 1));
        return {
          // Synthetic ids, negative so they never collide with a stored milestone.
          id: -(i + 1),
          household_id: input.householdId,
          label: onDate,
          on_date: onDate,
          params: {
            type: "expense_change",
            cash_flow_id: input.expenseFlowId,
            new_amount_monthly: asMoney(input.baselineMonthly * factor ** (i + 1)),
          },
        };
      }),
    },
  };
}

export interface AflossenVsBeleggenInput {
  householdId: number;
  /** Which CONTRIBUTION flow is the investing one — the beleggen arm raises it. */
  contributionFlowId: number;
  /** What that flow already puts away each month; the arm adds to it, never replaces. */
  contributionMonthly: number;
  /** The euros under debate: into the mortgage, or into the portfolio. */
  extraMonthly: number;
  /** First of the month both arms start, ISO. */
  startDate: string;
}

/** *The* Dutch household question: an extra €500 a month into the
 * mortgage, or into the portfolio?
 *
 * Two arms, one date, the same money — anything else rigs the comparison. Aflossen adds
 * an `extra_repayment` milestone (principal down, term shortens); beleggen raises the
 * chosen contribution flow by the same amount from the same month.
 *
 * Genuinely hard here rather than arithmetic, which is why it is worth a template: the
 * answer couples the mortgage rate against the return assumption, but also HRA,
 * eigenwoningforfait, Wet Hillen's phase-out and Box 3 — all four already modelled, and
 * all four moving in opposite directions as the balance falls.
 */
export function aflossenVsBeleggenScenarios(input: AflossenVsBeleggenInput): ScenarioCreate[] {
  const label = `€${Math.round(input.extraMonthly)}/mo`;
  const milestone = (params: Record<string, unknown>) => ({
    // Synthetic id: this milestone exists only inside the scenario diff.
    id: -1,
    household_id: input.householdId,
    label: input.startDate,
    on_date: input.startDate,
    params,
  });
  return [
    {
      household_id: input.householdId,
      name: `Aflossen ${label}`,
      overrides: {
        added_milestones: [
          milestone({ type: "extra_repayment", monthly_amount: asMoney(input.extraMonthly) }),
        ],
      },
    },
    {
      household_id: input.householdId,
      name: `Beleggen ${label}`,
      overrides: {
        added_milestones: [
          milestone({
            type: "contribution_change",
            cash_flow_id: input.contributionFlowId,
            new_amount_monthly: asMoney(input.contributionMonthly + input.extraMonthly),
          }),
        ],
      },
    },
  ];
}

export interface AllocationAccount {
  id: number;
  kind: "equity" | "bond";
  value: number;
}

export interface AllocationInput {
  householdId: number;
  /** Only the EQUITY and BOND accounts — cash, property and pension are not allocation. */
  accounts: AllocationAccount[];
  /** Equity percentages to compare, e.g. `[80, 60]` for 80/20 against 60/40. */
  splits: number[];
}

/** "80/20 or 60/40?" as a comparison rather than an answer.
 *
 * Each scenario restates today's equity and bond balances at a different split, holding
 * the invested total fixed — otherwise it compares allocation *and* wealth, and the
 * wealth would dominate. Within a kind the money keeps its existing proportions, so a
 * household with two trackers does not silently consolidate into one.
 *
 * Returns nothing when there is no bond side: with only equity accounts there is nowhere
 * for the non-equity share to sit, and a comparison that quietly invents an account
 * would be answering a different question. The caller says so instead.
 *
 * This is the honest form of the allocation question — a distribution to look at, not a
 * recommendation — which is also why the optimiser stays unbuilt (`docs/decisions.md`).
 */
export function allocationScenarios(input: AllocationInput): ScenarioCreate[] {
  const equity = input.accounts.filter((a) => a.kind === "equity");
  const bonds = input.accounts.filter((a) => a.kind === "bond");
  if (equity.length === 0 || bonds.length === 0) return [];

  const total = input.accounts.reduce((sum, a) => sum + a.value, 0);
  const equityNow = equity.reduce((sum, a) => sum + a.value, 0);
  const bondNow = bonds.reduce((sum, a) => sum + a.value, 0);

  /** Spread `target` across `group` in its existing proportions; an empty group's share
   * is split evenly, which only arises when that side currently holds nothing. */
  const spread = (group: AllocationAccount[], now: number, target: number) =>
    group.map((a) => ({
      id: a.id,
      value: now > 0 ? (a.value / now) * target : target / group.length,
    }));

  return input.splits.map((pct) => {
    const parts = [
      ...spread(equity, equityNow, (total * pct) / 100),
      ...spread(bonds, bondNow, (total * (100 - pct)) / 100),
    ];
    return {
      household_id: input.householdId,
      name: `${pct}/${100 - pct} aandelen/obligaties`,
      overrides: {
        accounts: Object.fromEntries(parts.map((p) => [p.id, { manual_value: asMoney(p.value) }])),
      },
    };
  });
}

export interface GlidepathInput {
  householdId: number;
  /** Equity share of the liquid investments at the first step, in percentage points. */
  startPct: number;
  /** Equity share at the last step, in percentage points. */
  endPct: number;
  /** Yearly steps after the first; the glide has `years + 1` rebalances. */
  years: number;
  /** The first step: a date (first of the month, ISO) or a person's age, as a milestone fires. */
  trigger: { onDate: string } | { personId: number; personName: string; age: number };
}

/** A share in tenths of a percentage point as the API's Decimal fraction: 725 is "0.725". */
const tenthsAsShare = (tenths: number): string =>
  `${Math.floor(tenths / 1000)}.${String(tenths % 1000).padStart(3, "0")}`;
const tenthsAsPct = (tenths: number): string => `${String(tenths / 10).replace(".", ",")}%`;

/** A glidepath: one `rebalance` a year from the start share to the end share, linear, so
 * equity falls as the date the money is needed comes closer. Its twin rebalances to
 * the start share on the same dates, so the two differ only in the share path.
 *
 * Both names carry the years and the start, so a rerun over other dates is a new pair
 * and a glide is never compared with a twin built for another one.
 *
 * Shares are whole tenths of a point, built as integers, so the strings carry no float
 * drift and the last step is exactly the end share.
 */
export function glidepathScenarios(
  input: GlidepathInput,
  t: (key: MsgKey) => string,
): ScenarioCreate[] {
  const start = Math.round(input.startPct * 10);
  const end = Math.round(input.endPct * 10);
  const n = input.years;
  const trigger = input.trigger;
  const span = (
    "onDate" in trigger
      ? t("plan.scenarios.glidepath.spanDate").replace("{month}", trigger.onDate.slice(0, 7))
      : t("plan.scenarios.glidepath.spanAge")
          .replace("{age}", String(trigger.age))
          .replace("{person}", trigger.personName)
  ).replace("{years}", String(n));
  const scenario = (name: string, shareAt: (i: number) => number): ScenarioCreate => ({
    household_id: input.householdId,
    name: name
      .replace("{from}", tenthsAsPct(start))
      .replace("{to}", tenthsAsPct(end))
      .replace("{span}", span),
    overrides: {
      added_milestones: Array.from({ length: n + 1 }, (_, i) => ({
        // Synthetic ids, negative so they never collide with a stored milestone.
        id: -(i + 1),
        household_id: input.householdId,
        label: `Rebalance ${tenthsAsPct(shareAt(i))}`,
        ...("onDate" in trigger
          ? { on_date: monthsAfter(trigger.onDate, 12 * i) }
          : { age_person_id: trigger.personId, age_years: trigger.age + i }),
        params: { type: "rebalance", equity_share: tenthsAsShare(shareAt(i)) },
      })),
    },
  });
  return [
    scenario(
      t("plan.scenarios.glidepath.glideName"),
      (i) => start + Math.round(((end - start) * i) / n),
    ),
    scenario(t("plan.scenarios.glidepath.flatName"), () => start),
  ];
}

/** A typed share in percentage points, Dutch comma or dot, from 0 to 100; else null.
 * The pattern refuses what `Number` would read as a share: "1e1", "0x10", "". */
export function parseSharePct(text: string): number | null {
  const trimmed = text.trim();
  if (!/^\d+([.,]\d+)?$/.test(trimmed)) return null;
  const n = Number(trimmed.replace(",", "."));
  return n <= 100 ? n : null;
}

export interface GlidepathFields {
  startText: string;
  endText: string;
  years: number;
  /** YYYY-MM of the first step; null when the trigger is incomplete. */
  firstMonth: string | null;
  /** YYYY-MM of today: the projection starts this month. */
  thisMonth: string;
  /** YYYY-MM the projection ends: the youngest person's life-expectancy birthday month. */
  endMonth: string | null;
}

/** The first thing wrong with the form, and the field it belongs to; null when the glide
 * would project. A milestone outside the projection window is a 400 from the engine, so
 * the past start and the overrun are caught here, before a scenario is saved. */
export function glidepathProblem(
  f: GlidepathFields,
): { field: "start" | "end" | "when" | "years"; key: MsgKey } | null {
  const start = parseSharePct(f.startText);
  const end = parseSharePct(f.endText);
  if (start === null) return { field: "start", key: "plan.scenarios.glidepath.error.share" };
  if (end === null) return { field: "end", key: "plan.scenarios.glidepath.error.share" };
  if (Math.round(start * 10) === Math.round(end * 10))
    return { field: "end", key: "plan.scenarios.glidepath.error.same" };
  if (f.firstMonth === null) return { field: "when", key: "plan.scenarios.glidepath.error.when" };
  if (f.firstMonth < f.thisMonth)
    return { field: "when", key: "plan.scenarios.glidepath.error.past" };
  if (!Number.isInteger(f.years) || f.years < 1)
    return { field: "years", key: "plan.scenarios.glidepath.error.years" };
  const lastMonth = monthsAfter(`${f.firstMonth}-01`, 12 * f.years).slice(0, 7);
  if (f.endMonth !== null && lastMonth >= f.endMonth)
    return { field: "years", key: "plan.scenarios.glidepath.error.overrun" };
  return null;
}

interface ShareAccount {
  id: number;
  kind: string;
  tax_treatment: string;
  manual_value?: string | null;
  liquid_from?: string | null;
}

/** An equity or bond account a rebalance can move money in and out of.
 *
 * NOTE: `OWNER_TAXED_TREATMENTS` is what every regime keeps out of the sweep and so out of
 * the rebalance (`sweep_excluded_treatments`): a pension wrapper's money stays where it is. */
export const rebalances = (a: { kind: string; tax_treatment: string }): boolean =>
  (a.kind === "equity" || a.kind === "bond") && !OWNER_TAXED_TREATMENTS.includes(a.tax_treatment);

/** Today's equity share of the accounts a rebalance moves that are liquid on `onDate`, in
 * percentage points to a tenth; null when they hold nothing. Each account opens at its latest
 * price point, or its manual value without one, as the projection opens it. */
export function equitySharePct(
  accounts: readonly ShareAccount[],
  points: readonly { account_id: number; date: string; value_eur: string }[],
  onDate: string,
): number | null {
  const latest = new Map<number, { date: string; value_eur: string }>();
  for (const p of points) {
    const seen = latest.get(p.account_id);
    if (!seen || p.date > seen.date) latest.set(p.account_id, p);
  }
  let equity = 0;
  let total = 0;
  for (const a of accounts) {
    if (!rebalances(a)) continue;
    if (a.liquid_from && a.liquid_from > onDate) continue;
    const cents = toCents(latest.get(a.id)?.value_eur ?? a.manual_value ?? "0");
    total += cents;
    if (a.kind === "equity") equity += cents;
  }
  return total > 0 ? Math.round((equity / total) * 1000) / 10 : null;
}

export function standardTaxScenarios(householdId: number, fromYear: number): ScenarioCreate[] {
  const years: number[] = [];
  for (let y = fromYear; y <= HORIZON_END_YEAR; y++) years.push(y);
  const everyYear = (fields: Record<string, string>): TaxOverrides => ({
    NL: Object.fromEntries(years.map((y) => [y, fields])),
  });
  return [
    {
      household_id: householdId,
      name: "Forfaitair continues",
      overrides: { tax: everyYear({ regime_switch_year: "9999" }) },
    },
    {
      household_id: householdId,
      name: "Box 3 at 40%",
      overrides: { tax: everyYear({ box3_rate: "0.40" }) },
    },
    {
      household_id: householdId,
      name: "Heffingsvrij vermogen frozen",
      overrides: { assumptions: { index_tax_allowances: false } },
    },
  ];
}

/** Why this household cannot compare a § 6013(g) joint return, or null when it can. The
 * engine refuses the same cases (`joint_election_spouse` and `validate_accounts` in
 * `tax/us/overlay.py`); a saved scenario would then show no line and no reason. */
export function jointReturnProblem(
  people: readonly Pick<Person, "id" | "us_person" | "us_filing_status">[],
  accounts: readonly Pick<Account, "name" | "kind" | "owner_person_id" | "overlay_treatment">[],
): { key: MsgKey; accounts: string } | null {
  const us = people.filter((p) => p.us_person);
  const others = people.filter((p) => !p.us_person);
  const status = us[0]?.us_filing_status;
  if (us.length !== 1 || others.length !== 1 || !status || status === "single")
    return { key: "plan.scenarios.jointReturn.needsCouple", accounts: "" };
  const unclassified = accounts.filter(
    (a) =>
      a.owner_person_id === others[0].id &&
      (a.kind === "equity" || a.kind === "bond") &&
      (!a.overlay_treatment || a.overlay_treatment === "us.pfic_none"),
  );
  return unclassified.length > 0
    ? {
        key: "plan.scenarios.jointReturn.needsClassification",
        accounts: unclassified.map((a) => a.name).join(", "),
      }
    : null;
}
