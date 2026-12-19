import { expect, test } from "vitest";
import type { BudgetPreview } from "../lib/api";
import { applyBody, defaultChoices, fileProblem, MAX_FILE_BYTES } from "./ImportBudgetSection";

const preview: BudgetPreview = {
  budget_name: "Lighthouse Keepers",
  first_month: "2026-01-01",
  last_month: "2026-11-01",
  months: 11,
  accounts: [
    {
      id: "a",
      name: "Harbour Current",
      balance: "18518.82",
      offbudget: false,
      closed: false,
      kind: "cash",
    },
    {
      id: "b",
      name: "Tidewater Index Fund",
      balance: "25750.50",
      offbudget: true,
      closed: false,
      kind: "equity",
    },
    {
      id: "c",
      name: "Old Rowing Club",
      balance: "0.00",
      offbudget: false,
      closed: true,
      kind: "cash",
    },
  ],
  spending: [
    { group: "Housing", monthly_average: "1250.00" },
    { group: "Usual Expenses", monthly_average: "440.61" },
    { group: null, monthly_average: "-5.00" },
  ],
  income_monthly_average: "3123.45",
  uncategorized_inflow_monthly_average: "0.00",
  currency: null,
  monthly_spending: [
    { month: "2026-01-01", spending: "1690.61" },
    { month: "2026-02-01", spending: "1702.00" },
  ],
};

test("the suggested kind is the default, and a closed account is skipped", () => {
  expect(defaultChoices(preview)).toEqual({
    a: { action: "new", kind: "cash", treatment: "" },
    b: { action: "new", kind: "equity", treatment: "" },
    c: { action: "skip", kind: "cash", treatment: "" },
  });
});

test("new, update and skip each map to their own list", () => {
  const body = applyBody(
    preview,
    {
      a: { action: "update:7", kind: "cash", treatment: "" },
      b: { action: "new", kind: "equity", treatment: "nl.box3_investment" },
      c: { action: "skip", kind: "cash", treatment: "" },
    },
    "groups",
    1,
    "Total",
    "Uncategorized",
  );
  expect(body.updates).toEqual([{ account_id: 7, manual_value: "18518.82" }]);
  expect(body.new_accounts).toEqual([
    {
      household_id: 1,
      name: "Tidewater Index Fund",
      kind: "equity",
      tax_treatment: "nl.box3_investment",
      manual_value: "25750.50",
    },
  ]);
  // The net refund group adds no flow.
  expect(body.cash_flows?.map((f) => [f.label, f.amount_monthly])).toEqual([
    ["Housing", "1250.00"],
    ["Usual Expenses", "440.61"],
  ]);
});

test("the total sums the same groups the per-group mode writes", () => {
  const body = applyBody(preview, defaultChoices(preview), "total", 1, "Total", "Uncategorized");
  expect(body.cash_flows).toEqual([
    { household_id: 1, label: "Total", kind: "expense", amount_monthly: "1690.61" },
  ]);
});

test("a new account with no treatment is sent as it is, and the server names it", () => {
  // The Apply button holds this back; the body itself does not guess a treatment.
  const choices = {
    ...defaultChoices(preview),
    b: { action: "skip", kind: "cash" as const, treatment: "" },
  };
  const body = applyBody(preview, choices, "groups", 1, "Total", "Uncategorized");
  expect(body.new_accounts?.map((a) => [a.name, a.tax_treatment])).toEqual([
    ["Harbour Current", ""],
  ]);
});

test("two Actual accounts mapped to one account are both sent, for the server to refuse", () => {
  // The picker hides a target another row already took; this is the body if both race.
  const body = applyBody(
    preview,
    {
      a: { action: "update:7", kind: "cash", treatment: "" },
      b: { action: "update:7", kind: "equity", treatment: "" },
      c: { action: "skip", kind: "cash", treatment: "" },
    },
    "groups",
    1,
    "Total",
    "Uncategorized",
  );
  expect(body.updates).toEqual([
    { account_id: 7, manual_value: "18518.82" },
    { account_id: 7, manual_value: "25750.50" },
  ]);
});

test("a file over 20 MiB is refused before it is read", () => {
  expect(fileProblem(MAX_FILE_BYTES)).toBeNull();
  expect(fileProblem(MAX_FILE_BYTES + 1)).toBe("import.tooLarge");
});

test("an account no kind fits is skipped, and a debt keeps its negative balance", () => {
  const sure: BudgetPreview = {
    ...preview,
    accounts: [
      {
        id: "v",
        name: "Rowing Boat",
        balance: "3000.00",
        offbudget: false,
        closed: false,
        kind: null,
      },
      {
        id: "d",
        name: "Gull Card",
        balance: "-450.00",
        offbudget: false,
        closed: false,
        kind: "debt",
      },
    ],
  };
  const choices = defaultChoices(sure);
  expect(choices).toEqual({
    v: { action: "skip", kind: "cash", treatment: "" },
    d: { action: "new", kind: "debt", treatment: "" },
  });
  const body = applyBody(sure, choices, "groups", 1, "Total", "Uncategorized");
  expect(body.new_accounts?.map((a) => [a.name, a.kind, a.manual_value])).toEqual([
    ["Gull Card", "debt", "-450.00"],
  ]);
});

test("every month of the window is sent, whichever spending mode is picked", () => {
  for (const mode of ["groups", "total"] as const) {
    const body = applyBody(preview, {}, mode, 1, "Total", "Uncategorized");
    expect(body.actual_months).toEqual([
      { household_id: 1, month: "2026-01-01", spending: "1690.61" },
      { household_id: 1, month: "2026-02-01", spending: "1702.00" },
    ]);
  }
});
