import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { translators } from "./i18n";
import {
  formatTaxValue,
  groupTaxFields,
  readTaxInput,
  type TaxField,
  taxInputText,
  taxValueError,
} from "./taxFields";

const field = (over: Partial<TaxField> = {}): TaxField => ({
  source_year: 2026,
  description: null,
  value: "0.36",
  unit: "/1",
  status: "final",
  source: "https://belastingdienst.nl",
  verified_on: "2026-07-23",
  ...over,
});

const groupEn = (fields: Record<string, TaxField>) => groupTaxFields(fields, "en");

// Intl inserts a non-breaking space after the currency symbol; normalise for readability.
const plain = (s: string) => s.replace(/\s/g, " ");

describe("groupTaxFields", () => {
  it("puts Box 3 and Box 1 fields under their subsection, in panel order", () => {
    const groups = groupEn({
      hra_max_rate: field(),
      box3_rate: field(),
      wwr_rate: field({ status: "proposed" }),
    });
    expect(groups.map((g) => g.id)).toEqual(["box3", "regime-b", "box1-home"]);
    expect(groups[0].rows.map((r) => r.name)).toEqual(["box3_rate"]);
    expect(groups[1].rows[0].field.status).toBe("proposed");
  });

  it("omits a group with no resolved fields", () => {
    const groups = groupEn({ box3_rate: field() });
    expect(groups).toHaveLength(1);
    expect(groups[0].id).toBe("box3");
  });

  it("keeps a field no group claims, labelled by the server's own description", () => {
    // A country whose figures the panel has no grouping for (AT today, the next one
    // tomorrow) used to render as an empty tax panel. Dropping a figure silently is the
    // one thing a panel whose job is to be believed must not do.
    const groups = groupEn({
      box3_rate: field(),
      future_rate: field({ description: "A rate the panel has no label for" }),
      mystery_field: field(),
    });
    const other = groups.find((g) => g.id === "other");
    expect(other?.rows.map((r) => r.name)).toEqual(["future_rate", "mystery_field"]);
    expect(other?.rows[0].label).toBe("A rate the panel has no label for");
    // No description and no registered label: the raw name, never nothing.
    expect(other?.rows[1].label).toBe("mystery_field");
    // "Other" comes last, after every group the panel does know how to order.
    expect(groups.at(-1)?.id).toBe("other");
  });

  it("shows the figures a payout reads and hides the AT wage tax no projection reads", () => {
    const groups = groupEn({
      box3_rate: field(),
      box1_rate_1: field(),
      labour_credit_max: field(),
      income_rate_7: field(),
      sonderzahlung_rate: field(),
      employee_credit: field(),
      social_insurance_ceiling: field(),
      kest_rate: field(),
    });
    expect(groups.flatMap((g) => g.rows.map((r) => r.name))).toEqual([
      "box3_rate",
      "box1_rate_1",
      "labour_credit_max",
      "income_rate_7",
      "sonderzahlung_rate",
      "kest_rate",
    ]);
  });

  it("labels a known field from its message in the reader's language", () => {
    expect(groupEn({ box3_rate: field() })[0].rows[0].label).toBe("Rate");
    expect(groupTaxFields({ box3_rate: field() }, "nl")[0].rows[0].label).toBe("Tarief");
  });
});

describe("NL field labels", () => {
  // Read from the YAML, so a figure added there without a label in both locales fails here.
  const yaml = readFileSync(
    new URL("../../../src/vuurtoren/tax/nl/parameters.yaml", import.meta.url),
    "utf8",
  );
  const names = [...yaml.matchAll(/^([a-z0-9_]+):/gm)].map((m) => m[1]);

  it("reads the NL fields", () => {
    expect(names).toContain("box1_rate_1");
  });

  it.each(["en", "nl"] as const)("labels every NL field in %s", (l) => {
    const messages = translators[l].messages;
    expect(names.filter((n) => !messages[`plan.tax.label.${n}`])).toEqual([]);
  });

  it("translates the descriptive Dutch words in English and keeps the tax names", () => {
    const en = (id: string) => translators.en._(id);
    const labels = names.map((n) => en(`plan.tax.label.${n}`) ?? "");
    const dutch =
      /\b(tarief|schijf|grens|afbouw\w*|opbouw|knikpunt|drempel|bij|eenmalig|jaarlijks|leeftijd)\b/i;
    expect(labels.filter((label) => dutch.test(label))).toEqual([]);
    expect(en("plan.tax.label.labour_credit_rate_1")).toBe("Arbeidskorting build-up rate 1");
  });
});

describe("groupTaxFields in Dutch", () => {
  it("labels the trailing group and the Austrian figures in the reader's language", () => {
    const groups = groupTaxFields(
      {
        box3_allowance_per_person: field({ unit: "currency" }),
        kest_rate: field({ description: "Kapitalertragsteuer on securities income." }),
        grunderwerbsteuer_rate: field({ description: "Grunderwerbsteuer, the property tax." }),
      },
      "nl",
    );
    expect(groups.map((g) => g.label)).toEqual([
      translators.nl._("plan.tax.group.box3"),
      translators.nl._("plan.tax.group.other"),
    ]);
    expect(groups.at(-1)?.label).toBe("Overig");
    const labels = groups.flatMap((g) => g.rows.map((r) => r.label));
    expect(labels).toEqual([
      "Heffingsvrij vermogen (per persoon)",
      translators.nl._("plan.tax.label.kest_rate"),
      translators.nl._("plan.tax.label.grunderwerbsteuer_rate"),
    ]);
    expect(labels.join(" ")).not.toMatch(/\b(on|the|per person)\b/);
  });
});

describe("formatTaxValue", () => {
  it("reads a rate as a percentage, not as the raw ratio", () => {
    expect(formatTaxValue("0.36", "/1", "EUR")).toBe("36%");
    expect(plain(formatTaxValue("0.0128", "/1", "EUR"))).toBe("1,28%");
  });

  it("drops cents a figure does not have and keeps the ones it does", () => {
    expect(plain(formatTaxValue("59357", "currency", "EUR"))).toBe("€ 59.357");
    expect(plain(formatTaxValue("59357.50", "currency", "EUR"))).toBe("€ 59.357,5");
  });

  it("uses the country's own currency", () => {
    expect(plain(formatTaxValue("200000", "currency", "USD"))).toBe("US$ 200.000");
  });

  it("renders a year or an age as a plain integer, never 2.028", () => {
    expect(formatTaxValue("2028", "year", "EUR")).toBe("2028");
    expect(formatTaxValue("35", "year", "EUR")).toBe("35");
  });

  it("passes an unannotated or unparseable value through untouched", () => {
    expect(formatTaxValue("0.36", null, "EUR")).toBe("0.36");
    expect(formatTaxValue("n/a", "/1", "EUR")).toBe("n/a");
  });
});

describe("taxValueError", () => {
  it("holds a rate to [0, 1] — the mistake is typing 36 for 36%", () => {
    expect(taxValueError("0.36", "/1")).toBeNull();
    expect(taxValueError("36", "/1")).toBe("plan.tax.error.rateRange");
    expect(taxValueError("-0.1", "/1")).toBe("plan.tax.error.rateRange");
  });

  it("refuses negative money and accepts cents", () => {
    expect(taxValueError("59357.50", "currency")).toBeNull();
    expect(taxValueError("-1", "currency")).toBe("plan.tax.error.negativeMoney");
  });

  it("requires whole years of 0 or more but no upper bound: the annotation also covers ages", () => {
    expect(taxValueError("2028", "year")).toBeNull();
    expect(taxValueError("35", "year")).toBeNull();
    expect(taxValueError("2028.5", "year")).toBe("plan.tax.error.wholeYear");
    expect(taxValueError("-5", "year")).toBe("plan.tax.error.wholeYear");
  });

  it("names an empty or unparseable box rather than sending it to the engine", () => {
    expect(taxValueError("", "/1")).toBe("plan.tax.error.empty");
    expect(taxValueError("  ", "currency")).toBe("plan.tax.error.empty");
    expect(taxValueError("0.", "/1")).toBeNull();
    expect(taxValueError("nul", "/1")).toBe("plan.tax.error.notANumber");
  });
});

describe("taxInputText", () => {
  it.each([
    ["0.36", "/1", "36"],
    ["0.0144", "/1", "1,44"],
    ["0.40", "/1", "40"],
    ["59357", "currency", "59357"],
    ["2028", "year", "2028"],
  ] as const)("pre-fills %s (%s) as %s", (value, unit, text) => {
    expect(taxInputText(value, unit)).toBe(text);
  });
});

describe("readTaxInput", () => {
  // The panel shows "€ 60.000" beside the box, so a Dutch reader types it back that way.
  // `Number()` read "60.000" as 60 and committed it.
  it.each([
    ["currency", "nl", "60.000", "60000", null],
    ["currency", "nl", "60000", "60000", null],
    // DESIGN.md's Dutch Numbers Rule: a reading a factor 1000 apart is refused in en.
    ["currency", "en", "60,000", null, "editor.amountAmbiguous"],
    ["currency", "en", "60,000.00", "60000.00", null],
    ["currency", "en", "60000", "60000", null],
    ["currency", "en", "1.250", null, "editor.amountAmbiguous"],
    ["currency", "nl", "-1", "-1", "plan.tax.error.negativeMoney"],
    ["currency", "nl", "59.357,50", "59357.50", null],
    // A rate is typed in percentage points, as the cell beside it shows it: "1" used to
    // be read as 100 %.
    ["/1", "nl", "36", "0.36", null],
    ["/1", "en", "36", "0.36", null],
    ["/1", "nl", "36%", "0.36", null],
    ["/1", "nl", "1,44", "0.0144", null],
    ["/1", "en", "1.44", "0.0144", null],
    ["/1", "nl", "1", "0.01", null],
    ["/1", "nl", "0", "0.00", null],
    ["/1", "nl", "0,36", "0.0036", null],
    ["/1", "nl", "101", "1.01", "plan.tax.error.rateRange"],
    ["/1", "nl", "-1", "-0.01", "plan.tax.error.rateRange"],
    ["year", "nl", "2028", "2028", null],
    ["year", "en", "35", "35", null],
    ["year", "nl", "2.026", "2026", null],
    ["year", "en", "2.026", null, "editor.amountAmbiguous"],
    ["year", "nl", "1,5", "1.5", "plan.tax.error.wholeYear"],
    ["year", "nl", "-5", "-5", "plan.tax.error.wholeYear"],
    [null, "nl", "0,5", "0.5", null],
    ["currency", "nl", "", null, "plan.tax.error.empty"],
    ["/1", "en", "nul", null, "plan.tax.error.notANumber"],
  ] as const)("%s, %s: %s reads as %s (error %s)", (unit, locale, typed, value, error) => {
    expect(readTaxInput(typed, unit, locale)).toEqual({ value, error });
  });
});
