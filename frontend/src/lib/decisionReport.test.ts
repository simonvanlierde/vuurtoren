import { describe, expect, it } from "vitest";
import {
  assumptionRows,
  checkpoints,
  optionChanges,
  planExclusions,
  planLabel,
  realRun0,
  reportRows,
  reportStatus,
  retirementLabels,
  retirementRequests,
  retirementRows,
  sameSeries,
  taxSource,
  uniqueLabels,
} from "./decisionReport";
import { type MsgKey, translators } from "./i18n";
import { formatEuros, formatPercent } from "./money";

const t = (key: MsgKey) => translators.en._(key);

/** `n` months from January 2026, ISO first-of-month. */
function months(n: number): string[] {
  return Array.from({ length: n }, (_, i) => {
    const y = 2026 + Math.floor(i / 12);
    return `${y}-${String((i % 12) + 1).padStart(2, "0")}-01`;
  });
}

describe("checkpoints", () => {
  it("takes every tenth year and always ends on the last month", () => {
    expect(checkpoints(361)).toEqual([0, 120, 240, 360]);
    expect(checkpoints(300)).toEqual([0, 120, 240, 299]);
  });

  it("keeps a horizon shorter than a step and an empty one", () => {
    expect(checkpoints(1)).toEqual([0]);
    expect(checkpoints(24)).toEqual([0, 23]);
    expect(checkpoints(0)).toEqual([]);
  });
});

describe("realRun0", () => {
  it("reads run 0 and deflates it to start-date euros", () => {
    const series = realRun0({
      months: months(3),
      net_worth: [
        [100, 210, 330],
        [999, 999, 999],
      ],
      inflation_factor: [1, 1.05, 1.1],
    });
    expect(series.months).toEqual(months(3));
    expect(series.values[0]).toBe(100);
    expect(series.values[1]).toBeCloseTo(200);
    expect(series.values[2]).toBeCloseTo(300);
  });
});

describe("reportRows", () => {
  it("reports b minus a", () => {
    const m = months(13);
    const rows = reportRows(
      { months: m, values: m.map(() => 100) },
      { months: m, values: m.map(() => 250) },
    );
    expect(rows.map((r) => r.diff)).toEqual([150, 150]);
    expect(rows.at(-1)).toMatchObject({ date: m[12], last: true, a: 100, b: 250 });
  });

  it("stops at the shorter horizon instead of inventing a zero", () => {
    const long = months(400);
    const short = months(250);
    const rows = reportRows(
      { months: long, values: long.map(() => 1) },
      { months: short, values: short.map(() => 2) },
    );
    expect(rows.map((r) => r.date)).toEqual([long[0], long[120], long[240], long[249]]);
    expect(rows.every((r) => r.b === 2 && r.diff === 1)).toBe(true);
  });

  it("leaves a missing or non-finite value and its difference empty", () => {
    const m = months(13);
    const rows = reportRows(
      { months: m, values: [1, ...m.slice(1).map(() => Number.NaN)] },
      { months: m, values: m.map(() => 5) },
    );
    expect(rows[0]).toMatchObject({ a: 1, b: 5, diff: 4 });
    expect(rows[1]).toMatchObject({ a: undefined, b: 5, diff: undefined });
  });

  it("never pairs values from different months", () => {
    const rows = reportRows(
      { months: ["2026-01-01"], values: [1] },
      { months: ["2026-02-01"], values: [2] },
    );
    expect(rows).toEqual([{ date: "2026-01-01", last: true, a: 1, b: undefined, diff: undefined }]);
  });
});

describe("uniqueLabels", () => {
  it("tells two options with one name apart", () => {
    expect(uniqueLabels("Buy", "Buy")).toEqual(["Buy (A)", "Buy (B)"]);
    expect(uniqueLabels("Rent", "Buy")).toEqual(["Rent", "Buy"]);
  });
});

describe("reportStatus", () => {
  const ready = { data: {}, isError: false, isPlaceholderData: false };
  it("waits for every compared projection, including one shown from a previous request", () => {
    expect(reportStatus([ready, { ...ready, isPlaceholderData: true }])).toBe("loading");
    expect(reportStatus([ready, { data: undefined, isError: false }])).toBe("loading");
  });
  it("waits for a refetch under the same key, whose old data is not a placeholder", () => {
    expect(reportStatus([ready, { ...ready, isFetching: true }])).toBe("loading");
  });
  it("says when a projection failed", () => {
    expect(reportStatus([ready, { data: undefined, isError: true }])).toBe("failed");
  });
  it("is ready when both are current", () => {
    expect(reportStatus([ready, ready])).toBe("ready");
  });
});

describe("assumptionRows", () => {
  const base = { inflation: 0.02, swr: 0.04, house_appreciation: 0.02 };
  const find = (rows: ReturnType<typeof assumptionRows>, label: string) =>
    rows.find((r) => r.label === label);

  it("prints a shared value once and a scenario's own value per option", () => {
    const rows = assumptionRows(t, base, [
      { assumptions: {}, tax: "published" },
      { assumptions: { inflation: 0.03 }, tax: "published" },
    ]);
    expect(find(rows, "Safe withdrawal rate (SWR)")).toEqual({
      label: "Safe withdrawal rate (SWR)",
      a: "4,0%",
      b: "4,0%",
    });
    expect(find(rows, "Inflation")).toMatchObject({ a: "2,0%", b: "3,0%" });
  });

  it("names where each option's tax figures come from", () => {
    const rows = assumptionRows(t, base, [
      { assumptions: {}, tax: "published" },
      { assumptions: { index_tax_allowances: false }, tax: "published" },
    ]);
    expect(find(rows, "Tax figures")).toEqual({
      label: "Tax figures",
      a: "As published for each tax year",
      b: "As published for each tax year, allowances not indexed for inflation",
    });
    const own = assumptionRows(t, base, [
      { assumptions: {}, tax: "published" },
      { assumptions: {}, tax: "scenario" },
    ]);
    expect(find(own, "Tax figures")?.b).toBe("Set by this scenario");
  });

  it("shows the guardrail each option runs with", () => {
    const rows = assumptionRows(
      t,
      { ...base, spending_rule: "guardrail", guardrail_band: 0.2, guardrail_cut: 0.1 },
      [
        { assumptions: {}, tax: "published" },
        { assumptions: { spending_rule: "fixed" }, tax: "published" },
      ],
    );
    expect(find(rows, "Spending guardrail")).toMatchObject({
      a: "On: spend 10,0% less when the withdrawal rate rises by 20,0%",
      b: "Off: spending stays as planned",
    });
  });

  it("labels every assumption a scenario can set, in its unit", () => {
    const rows = assumptionRows(t, base, [
      { assumptions: {}, tax: "published" },
      {
        assumptions: {
          coast_return: 0.05,
          coast_target_age: 60,
          state_pension_growth_months_per_decade: 0,
          usd_to_eur: "0.9",
          cash_buffer_mode: "fixed",
          cash_buffer_months: 3,
          cash_buffer_fixed: "25000",
          cash_buffer_inflation_linked: false,
          cash_buffer_deadband: 2,
          cash_sweep_order: "safest_first",
        },
        tax: "published",
      },
    ]);
    expect(rows.slice(5)).toEqual([
      { label: "Coast-FIRE return", a: "6,0%", b: "5,0%" },
      { label: "Coast-FIRE target age", a: "67", b: "60" },
      { label: "State pension age drift (months per decade)", a: "3", b: "0" },
      { label: "Euros per US dollar", a: "0,851", b: "0,900" },
      { label: "Cash buffer", a: "Months of expenses", b: "Fixed amount" },
      { label: "Cash buffer (months)", a: "6", b: "3" },
      { label: "Cash buffer (amount)", a: formatEuros(0), b: formatEuros(25000) },
      { label: "Cash buffer follows inflation", a: "Yes", b: "No" },
      { label: "Invest cash above (× buffer)", a: "1,5", b: "2" },
      { label: "Selling order for a shortfall", a: "Pro rata", b: "Safest first" },
    ]);
  });

  it("treats a value set to its default as unset", () => {
    const rows = assumptionRows(t, base, [
      { assumptions: {}, tax: "published" },
      { assumptions: { cash_buffer_mode: "months", coast_return: 0.06 }, tax: "published" },
    ]);
    expect(rows).toHaveLength(5);
  });

  it("keeps a value that differs from the default only below the shown precision", () => {
    const rows = assumptionRows(t, base, [
      { assumptions: {}, tax: "published" },
      { assumptions: { usd_to_eur: "0.8505", cash_buffer_months: 6.4 }, tax: "published" },
    ]);
    expect(find(rows, "Euros per US dollar")).toEqual({
      label: "Euros per US dollar",
      a: "0,851",
      b: "0,8505",
    });
    expect(find(rows, "Cash buffer (months)")).toMatchObject({ a: "6", b: "6,4" });
  });

  it("lists an override it has no label for rather than hiding it", () => {
    const rows = assumptionRows(t, base, [
      { assumptions: {}, tax: "published" },
      { assumptions: { future_field: 0.05 }, tax: "published" },
    ]);
    expect(find(rows, "future_field")).toEqual({ label: "future_field", a: "Default", b: "0.05" });
  });
});

describe("planExclusions", () => {
  it("says the plan column leaves out tax-panel edits and an unsaved milestone preview", () => {
    expect(planExclusions({})).toEqual([]);
    expect(planExclusions({ overrides: { tax: { NL: { 2027: { box3_rate: "0.4" } } } } })).toEqual([
      "plan.report.taxEditsExcluded",
    ]);
    expect(planExclusions({ overrides: { added_milestones: [{ label: "x" }] } } as never)).toEqual([
      "plan.report.previewExcluded",
    ]);
  });
});

describe("optionChanges", () => {
  it("lists household fields, added milestones and counts of changed flows and accounts", () => {
    expect(
      optionChanges(t, {
        household: { tax_country: "AT", fiscal_partners: true, life_expectancy_age: 90 },
        added_milestones: [
          { label: "Eerder stoppen", params: { type: "retire" } },
          { label: "", params: { type: "extra_repayment" } },
        ],
        cash_flows: { 3: { amount_monthly: "100.00" }, 4: { end_date: "2030-01-01" } },
        accounts: { 7: { manual_value: "1" } },
        assumptions: { inflation: 0.03 },
      }),
    ).toEqual([
      "Tax country: AT",
      "fiscale partners: Yes",
      "Plan until age: 90",
      "Milestones added: Eerder stoppen (Retire), Extra mortgage repayment",
      "Cash flows changed: 2",
      "Accounts changed: 1",
    ]);
  });

  it("is empty for the plan and for a scenario that only moves assumptions", () => {
    expect(optionChanges(t, {})).toEqual([]);
    expect(optionChanges(t, { assumptions: { inflation: 0.03 } })).toEqual([]);
  });
});

describe("planLabel", () => {
  it("names the published figures when the printed plan differs from the one on screen", () => {
    // The on-screen plan column's own name, so the printout points at it.
    const screen = "Older WWR assumption (2028 baseline)";
    expect(planLabel(t, [])).toBe(screen);
    expect(planLabel(t, ["plan.report.taxEditsExcluded"])).toBe(`${screen}, published tax figures`);
    expect(planLabel(t, ["plan.report.previewExcluded"])).toBe(`${screen}, published tax figures`);
  });
});

describe("taxSource", () => {
  it("names the tax panel's edits when the request carries them", () => {
    expect(taxSource({})).toBe("published");
    expect(taxSource({ overrides: { added_milestones: [{ label: "x" }] } } as never)).toBe(
      "published",
    );
    expect(taxSource({ overrides: { tax: { NL: { 2027: { box3_rate: "0.4" } } } } })).toBe("edits");
  });
});

describe("retirementRows", () => {
  const month = (iso?: string | null) => (iso ? iso.slice(0, 7) : "never");
  const answer = {
    retireDate: "2040-01-01",
    achieved: 0.871,
    probability: 0.85,
    runs: 1000,
    who: ["Alex", "Sam"],
    residualMonthly: 0,
    swr: 0.035,
    fiPlan: "2045-06-01",
    fiRetired: null,
  };
  const value = (rows: ReturnType<typeof retirementRows>, label: string) =>
    rows.find((r) => r.label === label)?.value;
  const fi = `FI date (${formatPercent(0.035)} withdrawal rate)`;

  it("states the date, the odds against the target, who stops and both FI dates", () => {
    const rows = retirementRows(t, month, answer);
    const [plan, retired] = retirementLabels(t, month, answer.retireDate);
    expect(retired).toBe("Stop in 2040-01");
    expect(value(rows, "Earliest date found")).toBe("2040-01");
    expect(value(rows, "Chance the money lasts")).toBe(
      `In 871 of 1.000 simulated market paths (${formatPercent(0.871)}) the money lasts to the end of the plan; the target was ${formatPercent(0.85)}.`,
    );
    expect(value(rows, "Who stops")).toBe("Alex, Sam");
    expect(value(rows, "Still earned afterwards")).toBe("Nothing: their income stops");
    // The plan's own withdrawal rate, not a fixed 4%.
    expect(value(rows, `${fi}, ${plan}`)).toBe("2045-06");
    // Not reaching FI is an answer, printed as one.
    expect(value(rows, `${fi}, ${retired}`)).toBe("never");
  });

  it("reads the same in Dutch", () => {
    const nl = (key: MsgKey) => translators.nl._(key);
    const rows = retirementRows(nl, month, answer);
    expect(value(rows, "Kans dat het geld genoeg is")).toBe(
      `In 871 van de 1.000 gesimuleerde marktpaden (${formatPercent(0.871)}) is het geld genoeg tot het eind van het plan; het doel was ${formatPercent(0.85)}.`,
    );
  });

  it("quotes a residual income in today's euros when they stop, as the solver reads it", () => {
    const rows = retirementRows(t, month, { ...answer, residualMonthly: 1500 });
    expect(value(rows, "Still earned afterwards")).toBe(
      `${formatEuros(1500)} a month, in today's euros when they stop`,
    );
  });

  it("quotes a share of the income that stops as a share", () => {
    const rows = retirementRows(t, month, { ...answer, residualShare: 0.5 });
    expect(value(rows, "Still earned afterwards")).toBe(
      `${formatPercent(0.5)} of the income that stops`,
    );
  });

  it("prints a dash, never 0, for odds the solver did not return", () => {
    const rows = retirementRows(t, month, { ...answer, achieved: null });
    expect(value(rows, "Chance the money lasts")).toMatch(
      /^In – of 1\.000 simulated market paths \(–\)/,
    );
  });
});

describe("sameSeries", () => {
  it("is true only when every month and value match", () => {
    const m = months(3);
    const a = { months: m, values: [1, 2, 3] };
    expect(sameSeries(a, { months: m, values: [1, 2, 3] })).toBe(true);
    expect(sameSeries(a, { months: m, values: [1, 2, 4] })).toBe(false);
    expect(sameSeries(a, { months: m.slice(0, 2), values: [1, 2] })).toBe(false);
  });
});

describe("retirementRequests", () => {
  it("runs the solver's plan as it is and retired on the found date, without solver fields", () => {
    const sent = {
      start: "2026-01-01",
      assumptions: { inflation: 0.03 },
      overrides: { tax: { NL: { 2027: { box3_rate: "0.4" } } } },
      person_ids: [1, 2],
      residual_monthly: "0",
      residual_share: "0.5",
      probability: 0.85,
      n_runs: 1000,
    };
    const [plan, retired] = retirementRequests(sent, "2040-01-01");
    const {
      person_ids: _i,
      residual_monthly: _r,
      residual_share: _s,
      probability: _p,
      n_runs: _n,
      ...expected
    } = sent;
    expect(plan).toEqual(expected);
    expect(retired).toEqual({
      ...expected,
      retire: {
        person_ids: [1, 2],
        residual_monthly: "0",
        residual_share: "0.5",
        at_date: "2040-01-01",
      },
    });
  });
});
