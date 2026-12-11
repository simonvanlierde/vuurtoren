import { renderToStaticMarkup } from "react-dom/server";
import { beforeAll, describe, expect, it, vi } from "vitest";
import { I18nProvider } from "../../lib/i18n";
import { Assumption } from "./AssumptionsRail";

describe("Assumption", () => {
  beforeAll(() => {
    vi.stubGlobal("localStorage", { getItem: () => "en", setItem: () => {} });
    vi.stubGlobal("navigator", { language: "en" });
  });

  it("announces the slider as the percentage the box shows, not a raw fraction", () => {
    const html = renderToStaticMarkup(
      <I18nProvider>
        <Assumption label="Inflation" value={0.0125} min={0} max={0.06} onChange={() => {}} />
      </I18nProvider>,
    );
    expect(html).toMatch(/<input[^>]*type="range"[^>]*aria-valuetext="1,25%"/);
  });
});
