import { describe, expect, it } from "vitest";
import { messages as en } from "../locales/en.mjs";
import { messages as nl } from "../locales/nl.mjs";
import { detectLocale } from "./i18n";

describe("detectLocale", () => {
  it("honours a stored choice over the browser", () => {
    expect(detectLocale("en", "nl-NL")).toBe("en");
    expect(detectLocale("nl", "en-US")).toBe("nl");
  });

  it("detects Dutch browsers, defaults everyone else to English", () => {
    expect(detectLocale(null, "nl-NL")).toBe("nl");
    expect(detectLocale(null, "nl")).toBe("nl");
    expect(detectLocale(null, "en-US")).toBe("en");
    expect(detectLocale(null, "de-DE")).toBe("en");
  });
});

describe("catalogs", () => {
  it("nl and en carry exactly the same keys", () => {
    expect(Object.keys(nl).sort()).toEqual(Object.keys(en).sort());
  });

  // Names, tax and US filing terms, and words Dutch shares with English. Anything else
  // that reads the same in both catalogs is an English string left in the Dutch UI.
  const SAME_IN_BOTH = new Set([
    "nav.plan",
    "demo.gate.title",
    "settings.household.fiscalPartners",
    "editor.person.usPerson",
    "editor.person.filingStatus",
    "editor.person.filing.single",
    "editor.person.filing.married_filing_separately",
    "editor.person.filing.married_filing_jointly",
    "plan.headline.coast",
    "plan.headline.was",
    "plan.tax.status",
    "plan.tax.group.box1-home",
    "plan.tax.label.aow_premium_rate",
    "plan.tax.label.wwr_loss_threshold",
    "plan.tax.label.jaarruimte_franchise",
    "plan.scenarios.table.scenario",
    "plan.scenarios.incomeShock.preset.sabbatical",
    "plan.scenarios.smile.heading",
    "plan.scenarios.aflossen.heading",
    "editor.account.ticker",
    "editor.milestone.type",
    "editor.milestone.giftExemption",
    "editor.milestone.annualRateHint",
  ]);

  it("translates every nl string that is not a name or a shared word", () => {
    const untranslated = Object.keys(en).filter(
      (id) =>
        !SAME_IN_BOTH.has(id) &&
        JSON.stringify(nl[id as keyof typeof nl]) === JSON.stringify(en[id as keyof typeof en]),
    );
    expect(untranslated).toEqual([]);
  });

  it("allow-lists only ids that still read the same in both catalogs", () => {
    const stale = [...SAME_IN_BOTH].filter(
      (id) =>
        JSON.stringify(nl[id as keyof typeof nl]) !== JSON.stringify(en[id as keyof typeof en]),
    );
    expect(stale).toEqual([]);
  });
});
