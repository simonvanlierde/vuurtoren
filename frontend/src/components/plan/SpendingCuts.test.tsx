import { renderToStaticMarkup } from "react-dom/server";
import { beforeAll, describe, expect, it, vi } from "vitest";
import { I18nProvider } from "../../lib/i18n";
import { formatPercent } from "../../lib/money";
import type { usePlanState } from "../../lib/usePlanState";
import { AssumptionsRail } from "./AssumptionsRail";
import { SpendingCuts } from "./SpendingCuts";

beforeAll(() => {
  vi.stubGlobal("localStorage", { getItem: () => "en", setItem: () => {} });
  vi.stubGlobal("navigator", { language: "en" });
  vi.stubGlobal("window", { matchMedia: () => ({ matches: true }) });
});

const wrap = (node: React.ReactNode) => renderToStaticMarkup(<I18nProvider>{node}</I18nProvider>);

describe("SpendingCuts", () => {
  it("states the share of runs that cut and for how long", () => {
    const html = wrap(<SpendingCuts cuts={{ share_of_runs: 0.3, median_months: 13.5 }} />);
    expect(html).toContain(`<strong>${formatPercent(0.3)}</strong> of runs cut spending`);
    expect(html).toContain("a median of <strong>14 months</strong> each");
  });

  it("says so when no run cut", () => {
    const html = wrap(<SpendingCuts cuts={{ share_of_runs: 0, median_months: null }} />);
    expect(html).toContain("No run cut spending.");
  });
});

describe("AssumptionsRail guardrail", () => {
  const plan = (guardrail: boolean, pensionPot = false) =>
    ({
      inflation: 0.02,
      swr: 0.04,
      houseAppreciation: 0.02,
      guardrail,
      guardrailBand: 0.2,
      guardrailCut: 0.1,
      assumptionsAreDefault: !guardrail,
      realTerms: false,
      minEndNetWorth: "",
      pensionDraw: "alongside",
      pensionPot,
    }) as unknown as ReturnType<typeof usePlanState>;

  it("shows the cut and the line only while the guardrail is on", () => {
    const off = wrap(<AssumptionsRail plan={plan(false)} />);
    expect(off).toContain("Spending guardrail");
    expect(off).not.toContain("Cut spending by");

    const on = wrap(<AssumptionsRail plan={plan(true)} />);
    expect(on).toContain("Cut when the withdrawal rate rises by");
    expect(on).toContain("Cut spending by");
  });

  it("offers the pension draw order only to a household with a pension pot", () => {
    expect(wrap(<AssumptionsRail plan={plan(false)} />)).not.toContain("Pension draw order");
    expect(wrap(<AssumptionsRail plan={plan(false, true)} />)).toContain("Pension draw order");
  });
});
