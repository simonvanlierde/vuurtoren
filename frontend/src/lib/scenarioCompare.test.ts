import { describe, expect, it } from "vitest";
import type { InlineOverrides } from "./api";
import { translators } from "./i18n";
import {
  aflossenVsBeleggenScenarios,
  allocationScenarios,
  buildOverlayRows,
  changesSomething,
  equitySharePct,
  glidepathProblem,
  glidepathScenarios,
  hasUserTaxOverride,
  incomeShockScenarios,
  jointReturnProblem,
  rentVsBuyScenarios,
  retirementSmileScenario,
  standardTaxScenarios,
} from "./scenarioCompare";

const overrides = (o: InlineOverrides): InlineOverrides => o;

describe("hasUserTaxOverride", () => {
  it("is true when a tax rate is hand-set", () => {
    expect(hasUserTaxOverride(overrides({ tax: { NL: { 2026: { box3_rate: "0.40" } } } }))).toBe(
      true,
    );
  });

  it("is false for an empty or absent tax group", () => {
    expect(hasUserTaxOverride(overrides({}))).toBe(false);
    expect(hasUserTaxOverride(overrides({ tax: {} }))).toBe(false);
    expect(hasUserTaxOverride(overrides({ tax: { NL: {} } }))).toBe(false);
  });

  it("is false for an assumptions-only override (not a user-edited rate)", () => {
    expect(hasUserTaxOverride(overrides({ assumptions: { index_tax_allowances: false } }))).toBe(
      false,
    );
  });
});

describe("buildOverlayRows", () => {
  it("pivots columns into one row per month, null for gaps", () => {
    const rows = buildOverlayRows(
      ["2026-01-01", "2026-02-01"],
      [
        { key: "baseline", netWorth: [100, 200] },
        { key: "s1", netWorth: [110] },
      ],
    );
    expect(rows).toEqual([
      { date: "2026-01-01", baseline: 100, s1: 110 },
      { date: "2026-02-01", baseline: 200, s1: null },
    ]);
  });
});

describe("standardTaxScenarios", () => {
  const set = standardTaxScenarios(7, 2026);

  it("creates the three data-independent templates", () => {
    expect(set.map((s) => s.name)).toEqual([
      "Forfaitair continues",
      "Box 3 at 40%",
      "Heffingsvrij vermogen frozen",
    ]);
    expect(set.every((s) => s.household_id === 7)).toBe(true);
  });

  it("keys tax overrides across the whole horizon so they bite every year", () => {
    const forfaitair = set[0].overrides.tax?.NL ?? {};
    const years = Object.keys(forfaitair).map(Number);
    expect(years).toContain(2026);
    expect(years).toContain(2028);
    expect(Math.max(...years)).toBe(2100);
    expect(forfaitair[2028]).toEqual({ regime_switch_year: "9999" });
    expect(set[1].overrides.tax?.NL?.[2050]).toEqual({ box3_rate: "0.40" });
  });

  it("marks the two rate scenarios and leaves the assumptions one plain", () => {
    expect(hasUserTaxOverride(set[0].overrides)).toBe(true);
    expect(hasUserTaxOverride(set[1].overrides)).toBe(true);
    expect(hasUserTaxOverride(set[2].overrides)).toBe(false);
    expect(set[2].overrides.assumptions).toEqual({ index_tax_allowances: false });
  });
});

describe("rentVsBuyScenarios", () => {
  const set = rentVsBuyScenarios({
    householdId: 7,
    rentFlowId: 3,
    rentAmount: 1200,
    nicerRentAmount: 1700,
    buyDate: "2027-06-01",
    priceA: 360000,
    priceB: 500000,
    mortgageA: 340000,
    annualRate: 0.042,
  });

  it("creates the four tax templates, named with their numbers", () => {
    expect(set.map((s) => s.name)).toEqual([
      "Stay renting €1200",
      "Rent nicer €1700",
      "Buy €360k",
      "Buy €500k",
    ]);
    expect(set.every((s) => s.household_id === 7)).toBe(true);
  });

  it("pins or raises the rent flow in the renting scenarios", () => {
    expect(set[0].overrides.cash_flows).toEqual({ 3: { amount_monthly: "1200.00" } });
    expect(set[1].overrides.cash_flows).toEqual({ 3: { amount_monthly: "1700.00" } });
  });

  it("ends the rent the month before the purchase (end_date is inclusive)", () => {
    expect(set[2].overrides.cash_flows).toEqual({ 3: { end_date: "2027-05-01" } });
    expect(set[3].overrides.cash_flows).toEqual({ 3: { end_date: "2027-05-01" } });
  });

  it("adds a BuyProperty milestone with Decimal-string params", () => {
    const m = set[2].overrides.added_milestones?.[0] as Record<string, unknown>;
    expect(m.on_date).toBe("2027-06-01");
    expect(m.params).toEqual({
      type: "buy_property",
      price: "360000",
      mortgage: "340000",
      annual_rate: "0.042",
    });
  });

  it("keeps the same down payment for the dearer purchase", () => {
    const m = set[3].overrides.added_milestones?.[0] as { params: { mortgage: string } };
    expect(m.params.mortgage).toBe("480000"); // 500k - (360k - 340k) down payment
  });
});

describe("incomeShockScenarios", () => {
  const set = incomeShockScenarios({
    householdId: 7,
    incomeFlowId: 4,
    baselineMonthly: 4000,
    startDate: "2028-03-01",
    months: 12,
    presets: [
      { key: "sabbatical", label: "Sabbatical", fraction: 0 },
      { key: "job_loss", label: "Job loss", fraction: 0.7 },
    ],
  });

  it("makes one scenario per preset", () => {
    expect(set.map((s) => s.name)).toEqual(["Sabbatical", "Job loss"]);
    expect(set.every((s) => s.household_id === 7)).toBe(true);
  });

  it("drops the income at the start month and restores it after", () => {
    const ms = set[1].overrides.added_milestones as Record<string, unknown>[];
    expect(ms).toHaveLength(2);
    expect(ms[0].on_date).toBe("2028-03-01");
    expect(ms[0].params).toEqual({
      type: "income_change",
      cash_flow_id: 4,
      new_amount_monthly: "2800.00",
    });
    expect(ms[1].on_date).toBe("2029-03-01");
    expect(ms[1].params).toEqual({
      type: "income_change",
      cash_flow_id: 4,
      new_amount_monthly: "4000.00",
    });
  });

  it("a total stop is 0, not a missing milestone", () => {
    const ms = set[0].overrides.added_milestones as Record<string, unknown>[];
    expect((ms[0].params as { new_amount_monthly: string }).new_amount_monthly).toBe("0.00");
  });

  it("rolls the restore date across a year boundary", () => {
    const [s] = incomeShockScenarios({
      householdId: 1,
      incomeFlowId: 2,
      baselineMonthly: 1000,
      startDate: "2028-11-01",
      months: 4,
      presets: [{ key: "job_loss", label: "X", fraction: 0.5 }],
    });
    const ms = s.overrides.added_milestones as Record<string, unknown>[];
    expect(ms[1].on_date).toBe("2029-03-01");
  });

  it("omits the restore milestone when the shock is permanent", () => {
    const [s] = incomeShockScenarios({
      householdId: 1,
      incomeFlowId: 2,
      baselineMonthly: 1000,
      startDate: "2028-01-01",
      months: null,
      presets: [{ key: "disability", label: "Disability", fraction: 0.7 }],
    });
    // Permanent by choice — a restore milestone would silently un-do it.
    expect(s.overrides.added_milestones).toHaveLength(1);
  });

  it("gives each scenario a synthetic milestone id, never a real one", () => {
    const ms = set[0].overrides.added_milestones as Record<string, unknown>[];
    expect(ms.every((m) => (m.id as number) < 0)).toBe(true);
  });
});

describe("retirementSmileScenario", () => {
  const s = retirementSmileScenario({
    householdId: 7,
    expenseFlowId: 9,
    baselineMonthly: 3000,
    startDate: "2040-01-01",
    annualDeclinePct: 2,
    years: 3,
  });

  it("steps the expense down once a year, in real terms", () => {
    const ms = s.overrides.added_milestones as Record<string, unknown>[];
    expect(ms.map((m) => m.on_date)).toEqual(["2041-01-01", "2042-01-01", "2043-01-01"]);
    const amounts = ms.map((m) => (m.params as { new_amount_monthly: string }).new_amount_monthly);
    // 3000 x 0.98^n, quoted in the euros of the change month — the engine re-bases an
    // inflation-linked flow there, so a nominal step is a real decline.
    expect(amounts).toEqual(["2940.00", "2881.20", "2823.58"]);
  });

  it("stops declining after `years` — the smile flattens, it does not fall forever", () => {
    const ms = s.overrides.added_milestones as unknown[];
    expect(ms).toHaveLength(3);
  });

  it("targets the chosen expense flow with expense_change", () => {
    const ms = s.overrides.added_milestones as Record<string, unknown>[];
    expect((ms[0].params as { type: string; cash_flow_id: number }).type).toBe("expense_change");
    expect((ms[0].params as { cash_flow_id: number }).cash_flow_id).toBe(9);
  });

  it("emits nothing at a zero decline rather than a run of identical milestones", () => {
    const flat = retirementSmileScenario({
      householdId: 7,
      expenseFlowId: 9,
      baselineMonthly: 3000,
      startDate: "2040-01-01",
      annualDeclinePct: 0,
      years: 3,
    });
    expect(flat.overrides.added_milestones).toEqual([]);
  });
});

describe("aflossenVsBeleggenScenarios", () => {
  const set = aflossenVsBeleggenScenarios({
    householdId: 7,
    contributionFlowId: 4,
    contributionMonthly: 1000,
    extraMonthly: 500,
    startDate: "2027-01-01",
  });

  it("makes exactly two symmetric arms", () => {
    expect(set.map((s) => s.name)).toEqual(["Aflossen €500/mo", "Beleggen €500/mo"]);
  });

  it("puts the extra onto the mortgage in the aflossen arm", () => {
    const ms = set[0].overrides.added_milestones as Record<string, unknown>[];
    expect(ms).toHaveLength(1);
    expect(ms[0].on_date).toBe("2027-01-01");
    expect(ms[0].params).toEqual({ type: "extra_repayment", monthly_amount: "500.00" });
  });

  it("puts the same money into the contribution flow in the beleggen arm", () => {
    const ms = set[1].overrides.added_milestones as Record<string, unknown>[];
    expect(ms).toHaveLength(1);
    expect(ms[0].on_date).toBe("2027-01-01");
    // Raised, not replaced: the household keeps investing what it already was.
    expect(ms[0].params).toEqual({
      type: "contribution_change",
      cash_flow_id: 4,
      new_amount_monthly: "1500.00",
    });
  });

  it("starts both arms on the same date, or the comparison is rigged", () => {
    const dates = set.map(
      (s) => (s.overrides.added_milestones as Record<string, unknown>[])[0].on_date,
    );
    expect(dates[0]).toBe(dates[1]);
  });
});

describe("allocationScenarios", () => {
  const accounts = [
    { id: 1, kind: "equity" as const, value: 60000 },
    { id: 2, kind: "equity" as const, value: 20000 },
    { id: 3, kind: "bond" as const, value: 20000 },
  ];
  const set = allocationScenarios({ householdId: 7, accounts, splits: [80, 60] });

  it("makes one scenario per split, named for it", () => {
    expect(set.map((s) => s.name)).toEqual([
      "80/20 aandelen/obligaties",
      "60/40 aandelen/obligaties",
    ]);
  });

  it("keeps the invested total identical, or it is not an allocation comparison", () => {
    for (const s of set) {
      const patched = s.overrides.accounts as Record<number, { manual_value: string }>;
      const total = Object.values(patched).reduce((sum, p) => sum + Number(p.manual_value), 0);
      expect(total).toBeCloseTo(100000, 2);
    }
  });

  it("splits within a kind in proportion to what is already there", () => {
    const p = set[0].overrides.accounts as Record<number, { manual_value: string }>;
    // 80% of 100k across two equity accounts holding 60k and 20k -> 3:1.
    expect(p[1].manual_value).toBe("60000.00");
    expect(p[2].manual_value).toBe("20000.00");
    expect(p[3].manual_value).toBe("20000.00");
  });

  it("moves money when the split differs from today's", () => {
    const p = set[1].overrides.accounts as Record<number, { manual_value: string }>;
    expect(Number(p[1].manual_value) + Number(p[2].manual_value)).toBeCloseTo(60000, 2);
    expect(Number(p[3].manual_value)).toBeCloseTo(40000, 2);
  });

  it("handles an all-equity split without dividing by zero on the bond side", () => {
    const [all] = allocationScenarios({ householdId: 7, accounts, splits: [100] });
    const p = all.overrides.accounts as Record<number, { manual_value: string }>;
    expect(Number(p[3].manual_value)).toBe(0);
    expect(Number(p[1].manual_value) + Number(p[2].manual_value)).toBeCloseTo(100000, 2);
  });

  it("returns nothing when there is no bond side to shift into", () => {
    const equityOnly = [{ id: 1, kind: "equity" as const, value: 50000 }];
    expect(allocationScenarios({ householdId: 7, accounts: equityOnly, splits: [60] })).toEqual([]);
  });
});

describe("changesSomething", () => {
  it("is false for a saved baseline with nothing in it", () => {
    expect(changesSomething(overrides({}))).toBe(false);
    expect(changesSomething(overrides({ tax: {}, added_milestones: [], accounts: {} }))).toBe(
      false,
    );
  });

  it("is true once any group holds an edit", () => {
    expect(changesSomething(overrides({ assumptions: { swr: "0.035" } }))).toBe(true);
    expect(changesSomething(overrides({ tax: { NL: { 2026: { box3_rate: "0.40" } } } }))).toBe(
      true,
    );
  });
});

describe("glidepathScenarios", () => {
  type Ms = {
    id: number;
    on_date?: string;
    age_person_id?: number;
    age_years?: number;
    params: { type: string; equity_share: string };
  };
  const en = (k: Parameters<typeof translators.en._>[0]) => translators.en._(k);
  const nl = (k: Parameters<typeof translators.nl._>[0]) => translators.nl._(k);
  const milestones = (s: { overrides: InlineOverrides }) => s.overrides.added_milestones as Ms[];
  const byDate = {
    householdId: 7,
    startPct: 80,
    endPct: 40,
    years: 10,
    trigger: { onDate: "2040-01-01" },
  };
  const [glide, flat] = glidepathScenarios(byDate, en);

  it("emits one rebalance a year, start and end included", () => {
    const ms = milestones(glide);
    expect(ms).toHaveLength(11);
    expect(ms.every((m) => m.params.type === "rebalance")).toBe(true);
    expect(ms.map((m) => m.on_date).slice(0, 3)).toEqual([
      "2040-01-01",
      "2041-01-01",
      "2042-01-01",
    ]);
    expect(ms.at(-1)?.on_date).toBe("2050-01-01");
  });

  it("glides linearly from the start share to exactly the end share", () => {
    expect(milestones(glide).map((m) => m.params.equity_share)).toEqual([
      "0.800",
      "0.760",
      "0.720",
      "0.680",
      "0.640",
      "0.600",
      "0.560",
      "0.520",
      "0.480",
      "0.440",
      "0.400",
    ]);
  });

  it("writes shares with no float drift, rounded to a tenth of a point", () => {
    // 0.7 - 0.1 * 3 is 0.39999999999999997 in floats; a third of a point is not a tenth.
    const [s] = glidepathScenarios({ ...byDate, startPct: 72.5, years: 3 }, en);
    expect(milestones(s).map((m) => m.params.equity_share)).toEqual([
      "0.725",
      "0.617",
      "0.508",
      "0.400",
    ]);
  });

  it("names both scenarios after the shares, the years and the start, in the UI language", () => {
    expect(glide.name).toBe("Glidepath 80% → 40%, 10 yrs from 2040-01");
    expect(flat.name).toBe("No glide 80%, 10 yrs from 2040-01");
    const [nlGlide, nlFlat] = glidepathScenarios({ ...byDate, startPct: 72.5 }, nl);
    expect(nlGlide.name).toBe("Glijpad 72,5% → 40%, 10 j vanaf 2040-01");
    expect(nlFlat.name).toBe("Geen glijpad 72,5%, 10 j vanaf 2040-01");
    // A rerun over other dates or years is a new pair, not a silent no-op.
    const other = glidepathScenarios({ ...byDate, years: 5 }, en).map((s) => s.name);
    expect(other).not.toContain(glide.name);
    expect(other).not.toContain(flat.name);
  });

  it("pairs the glide with a twin that rebalances to the start share on the same dates", () => {
    const ms = milestones(flat);
    expect(ms).toHaveLength(11);
    expect(ms.map((m) => m.on_date)).toEqual(milestones(glide).map((m) => m.on_date));
    expect(new Set(ms.map((m) => m.params.equity_share))).toEqual(new Set(["0.800"]));
  });

  it("fires by age, one year of age per step", () => {
    const [s] = glidepathScenarios(
      {
        ...byDate,
        startPct: 90,
        endPct: 50,
        years: 2,
        trigger: { personId: 3, personName: "Robin", age: 55 },
      },
      en,
    );
    expect(s.name).toBe("Glidepath 90% → 50%, 2 yrs from age 55 (Robin)");
    const ms = milestones(s);
    expect(ms.map((m) => [m.age_person_id, m.age_years, m.on_date])).toEqual([
      [3, 55, undefined],
      [3, 56, undefined],
      [3, 57, undefined],
    ]);
    // Synthetic ids, negative and distinct so the engine fires them in order.
    expect(new Set(ms.map((m) => m.id)).size).toBe(3);
  });
});

describe("glidepathProblem", () => {
  const ok = {
    startText: "80",
    endText: "40",
    years: 10,
    firstMonth: "2030-01",
    thisMonth: "2026-12",
    endMonth: "2080-06",
  };

  it("accepts a glide inside the projection", () => {
    expect(glidepathProblem(ok)).toBeNull();
  });

  it.each([["1e1"], ["0x10"], [""], ["100,5"], ["-5"], ["72,"]])(
    "refuses %j as a share",
    (text) => {
      expect(glidepathProblem({ ...ok, startText: text })).toEqual({
        field: "start",
        key: "plan.scenarios.glidepath.error.share",
      });
    },
  );

  it("reads a Dutch decimal comma and a dot alike", () => {
    expect(glidepathProblem({ ...ok, startText: "72,5" })).toBeNull();
    expect(glidepathProblem({ ...ok, endText: "40.5" })).toBeNull();
  });

  it("refuses a glide that goes nowhere", () => {
    expect(glidepathProblem({ ...ok, endText: "80,0" })).toEqual({
      field: "end",
      key: "plan.scenarios.glidepath.error.same",
    });
  });

  it("refuses a start in the past, which the engine rejects with a 400", () => {
    expect(glidepathProblem({ ...ok, firstMonth: "2026-11" })).toEqual({
      field: "when",
      key: "plan.scenarios.glidepath.error.past",
    });
    expect(glidepathProblem({ ...ok, firstMonth: "2026-12" })).toBeNull();
  });

  it("refuses a last step at or after the end of the projection", () => {
    // 2030-01 plus 50 years is 2080-01, the last month before 2080-06.
    expect(glidepathProblem({ ...ok, years: 50 })).toBeNull();
    expect(glidepathProblem({ ...ok, firstMonth: "2030-06", years: 50 })).toEqual({
      field: "years",
      key: "plan.scenarios.glidepath.error.overrun",
    });
  });

  it("refuses fractional or zero years and a missing start", () => {
    expect(glidepathProblem({ ...ok, years: 0 })?.field).toBe("years");
    expect(glidepathProblem({ ...ok, years: 2.5 })?.field).toBe("years");
    expect(glidepathProblem({ ...ok, firstMonth: null })).toEqual({
      field: "when",
      key: "plan.scenarios.glidepath.error.when",
    });
  });
});

describe("equitySharePct", () => {
  const account = (
    id: number,
    kind: string,
    manual: string,
    liquid_from: string | null = null,
    tax_treatment = "nl.box3_investment",
  ) => ({
    id,
    kind,
    tax_treatment,
    manual_value: manual,
    liquid_from,
  });

  it("values an account at its latest price point, as the projection opens it", () => {
    const accounts = [account(1, "equity", "10000.00"), account(2, "bond", "10000.00")];
    const points = [
      { account_id: 1, date: "2026-01-01", value_eur: "20000.00" },
      { account_id: 1, date: "2026-06-01", value_eur: "30000.00" },
    ];
    expect(equitySharePct(accounts, points, "2030-01-01")).toBe(75);
  });

  it("counts only what is liquid when the glide starts", () => {
    const accounts = [
      account(1, "equity", "6000.00"),
      account(2, "bond", "4000.00"),
      account(3, "equity", "90000.00", "2035-01-01"),
      account(4, "pension", "50000.00"),
      account(5, "cash", "5000.00"),
    ];
    expect(equitySharePct(accounts, [], "2030-01-01")).toBe(60);
    expect(equitySharePct(accounts, [], "2035-01-01")).toBe(96);
  });

  it("leaves out a pension wrapper's equity, which the rebalance never moves", () => {
    const accounts = [
      account(1, "equity", "200000.00", null, "nl.box1_pension"),
      account(2, "equity", "100000.00"),
      account(3, "bond", "100000.00"),
    ];
    expect(equitySharePct(accounts, [], "2030-01-01")).toBe(50);
  });

  it("has no share when the equity and bond accounts hold nothing", () => {
    expect(
      equitySharePct([account(1, "equity", "0.00"), account(2, "bond", "0.00")], [], "2030-01-01"),
    ).toBeNull();
  });
});

describe("jointReturnProblem", () => {
  const sam = { id: 1, us_person: true, us_filing_status: "married_filing_separately" } as const;
  const alex = { id: 2, us_person: false, us_filing_status: null };
  const fund = {
    name: "Fund",
    kind: "equity",
    owner_person_id: 2,
    overlay_treatment: null,
  } as const;

  it("asks for one married US person and one other person", () => {
    const key = "plan.scenarios.jointReturn.needsCouple";
    expect(jointReturnProblem([sam], [])?.key).toBe(key);
    expect(jointReturnProblem([sam, { ...sam, id: 2 }], [])?.key).toBe(key);
    expect(jointReturnProblem([sam, alex, { ...alex, id: 3 }], [])?.key).toBe(key);
    expect(jointReturnProblem([{ ...sam, us_filing_status: "single" }, alex], [])?.key).toBe(key);
  });

  it("names the spouse's unclassified investments, and only those", () => {
    const people = [sam, alex];
    const others = [
      { ...fund, name: "Mine", owner_person_id: 1 },
      { ...fund, name: "Cash", kind: "cash" as const },
    ];
    expect(jointReturnProblem(people, [...others, fund])).toEqual({
      key: "plan.scenarios.jointReturn.needsClassification",
      accounts: "Fund",
    });
    expect(
      jointReturnProblem(people, [...others, { ...fund, overlay_treatment: "us.pfic_mtm" }]),
    ).toBeNull();
  });
});
