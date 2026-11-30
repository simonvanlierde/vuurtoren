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
    expect(html).toContain(`In ${formatPercent(0.3)} of runs you cut spending at least once`);
    expect(html).toContain("median of 14 months");
  });

  it("says so when no run cut", () => {
    const html = wrap(<SpendingCuts cuts={{ share_of_runs: 0, median_months: null }} />);
    expect(html).toContain("No run cut spending.");
  });
});

describe("AssumptionsRail guardrail", () => {
  const plan = (guardrail: boolean) =>
    ({
      inflation: 0.02,
      swr: 0.04,
      houseAppreciation: 0.02,
      guardrail,
      guardrailThreshold: 0.8,
      guardrailCut: 0.1,
      assumptionsAreDefault: !guardrail,
      realTerms: false,
      minEndNetWorth: "",
    }) as unknown as ReturnType<typeof usePlanState>;

  it("shows the cut and the line only while the guardrail is on", () => {
    const off = wrap(<AssumptionsRail plan={plan(false)} />);
    expect(off).toContain("Spending guardrail");
    expect(off).not.toContain("Cut spending by");

    const on = wrap(<AssumptionsRail plan={plan(true)} />);
    expect(on).toContain("Cut below (share of plan)");
    expect(on).toContain("Cut spending by");
  });
});
