import { renderToStaticMarkup } from "react-dom/server";
import { beforeAll, describe, expect, it, vi } from "vitest";
import type { ProjectionResponse, SensitivityResult } from "../../lib/api";
import { I18nProvider } from "../../lib/i18n";
import { formatEuros } from "../../lib/money";
import { CrossoverPanel } from "./CrossoverPanel";
import { CumulativeTaxPanel } from "./CumulativeTaxPanel";
import { bandColumns } from "./OnzekerheidLens";
import { SensitivityPanel } from "./SensitivityPanel";

beforeAll(() => {
  vi.stubGlobal("window", { matchMedia: () => ({ matches: false }) });
  vi.stubGlobal("localStorage", { getItem: () => "en", setItem: () => {} });
  vi.stubGlobal("navigator", { language: "en" });
});

const en = (node: React.ReactNode) => renderToStaticMarkup(<I18nProvider>{node}</I18nProvider>);

// Prices double in the last month, so a deflated series halves there.
const crossover = {
  months: ["2040-01-01", "2040-02-01", "2040-03-01"],
  inflation_factor: [1, 1, 2],
  investment_income: [[0, 1000, 4000]],
  flow_totals: { expenses: [0, 2000, 2000] },
} as unknown as ProjectionResponse;

describe("the crossover chart", () => {
  it("says it is per month and in today's euros, and draws today's euros", () => {
    const html = en(<CrossoverPanel data={crossover} real />);
    expect(html).toContain("Passive income vs expenses, per month");
    expect(html).toMatch(/In today(&#x27;|')s euros/);
    // Passive income ends at 4000 nominal, expenses at 1000 once deflated.
    expect(html).toContain(`end ${formatEuros(1000)}`);
    expect(html).not.toContain(formatEuros(4000));
    expect(html).toContain("Crossover: February 2040");
  });

  it("says when it draws euros of each year", () => {
    const html = en(<CrossoverPanel data={crossover} real={false} />);
    expect(html).toContain("In euros of the year shown");
    expect(html).toContain(`end ${formatEuros(4000)}`);
  });
});

// Two tax years; the second closes after prices doubled.
const tax = {
  months: ["2040-01-01", "2041-01-01", "2042-01-01"],
  inflation_factor: [1, 1, 2],
  tax_paid: { investment_tax: [[100, 400]] },
  fire: { net_swr: 0.04 },
} as unknown as ProjectionResponse;

describe("the cumulative tax chart", () => {
  const render = (real: boolean) =>
    en(
      <CumulativeTaxPanel
        data={tax}
        grossSwr={0.04}
        country="AT"
        request={{ start: "2040-01-01" }}
        real={real}
      />,
    );

  it("adds each year's tax in today's euros", () => {
    const html = render(true);
    expect(html).toMatch(/In today(&#x27;|')s euros/);
    expect(html).toContain(`costs you ${formatEuros(300)}`);
  });

  it("adds the euros of each year when asked", () => {
    const html = render(false);
    expect(html).toContain("In euros of the year shown");
    expect(html).toContain(`costs you ${formatEuros(500)}`);
  });

  it("calls a net refund a refund, not a negative cost", () => {
    // Austria's Regelbesteuerungsoption can hand back more KESt than a year charges.
    const refund = { ...tax, tax_paid: { investment_tax: [[-100, -400]] } } as ProjectionResponse;
    const html = en(
      <CumulativeTaxPanel
        data={refund}
        grossSwr={0.04}
        country="AT"
        request={{ start: "2040-01-01" }}
        real={false}
      />,
    );
    expect(html).toContain(`net refund of ${formatEuros(500)}`);
    expect(html).not.toContain("costs you");
  });

  it("calls a net refund a refund for a Dutch household that lived in Austria too", () => {
    const refund = { ...tax, tax_paid: { investment_tax: [[-100, -400]] } } as ProjectionResponse;
    const html = en(
      <CumulativeTaxPanel
        data={refund}
        grossSwr={0.04}
        country="NL"
        request={{ start: "2040-01-01" }}
        real={false}
      />,
    );
    expect(html).toContain(`net refund of ${formatEuros(500)}`);
    expect(html).not.toContain("Box 3 costs you");
  });
});

describe("the sensitivity tornado", () => {
  const result = (metric: "fi_year" | "end_net_worth") =>
    ({
      metric,
      baseline: 100,
      rows: [{ knob: "inflation", low: 90, high: 110 }],
    }) as unknown as SensitivityResult;

  // The server deflates end net worth whatever the display toggle says.
  it("says end net worth is in today's euros", () => {
    expect(en(<SensitivityPanel data={result("end_net_worth")} />)).toMatch(
      /In today(&#x27;|')s euros/,
    );
  });

  it("names no euro basis for a ranking in years", () => {
    expect(en(<SensitivityPanel data={result("fi_year")} />)).not.toContain("euros");
  });
});

describe("the uncertainty CSV", () => {
  it("exports the bands the fan draws, named by their basis", () => {
    const bands = { p10: [100.4], p50: [200.6], p90: [300] };
    const real = bandColumns(["2040-01-01"], bands, true);
    expect(real.map((c) => c.header)).toEqual([
      "month",
      "p10_eur_real",
      "p50_eur_real",
      "p90_eur_real",
    ]);
    expect(real.slice(1).map((c) => c.values)).toEqual([[100], [201], [300]]);
    expect(bandColumns(["2040-01-01"], bands, false)[1].header).toBe("p10_eur_nominal");
  });
});
