import { renderToStaticMarkup } from "react-dom/server";
import { beforeAll, expect, it, vi } from "vitest";
import { I18nProvider } from "../../lib/i18n";
import { ModelLimits } from "./ModelLimits";

vi.mock("../../lib/api", () => ({
  useMeta: () => ({
    data: {
      tax_country: "NL",
      overlay_countries: ["US"],
      limitations: [
        { direction: "either", en: "A Dutch limit.", nl: "Een Nederlandse grens." },
        { direction: "overstates", en: "The NIIT is uncredited.", nl: "De NIIT kent geen credit." },
      ],
    },
  }),
}));

beforeAll(() => {
  vi.stubGlobal("localStorage", { getItem: () => "en", setItem: () => {} });
  vi.stubGlobal("navigator", { language: "en" });
});

it("shows the US list beside the residence country's for a US household", () => {
  const html = renderToStaticMarkup(
    <I18nProvider>
      <ModelLimits />
    </I18nProvider>,
  );
  expect(html).toContain("NL + US");
  expect(html).toContain("A Dutch limit.");
  expect(html).toContain("The NIIT is uncredited.");
});
