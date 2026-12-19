/** The start screen's status line and error state, rendered through `react-dom/server`
 * (the gate itself renders its children outside the browser build). */
import { renderToStaticMarkup } from "react-dom/server";
import { beforeAll, describe, expect, it, vi } from "vitest";
import { I18nProvider } from "../lib/i18n";
import { messages as en } from "../locales/en.mjs";
import { clearExample, GateActions, statusKey } from "./PyodideGate";
import { isUnsaved, noteResponse } from "./unsaved";

beforeAll(() => {
  vi.stubGlobal("localStorage", { getItem: () => "en", setItem: () => {} });
  vi.stubGlobal("navigator", { language: "en" });
  // unsaved.ts toggles a window beforeunload listener; node has no window.
  const win = new EventTarget();
  vi.stubGlobal("addEventListener", win.addEventListener.bind(win));
  vi.stubGlobal("removeEventListener", win.removeEventListener.bind(win));
});

const render = (node: React.ReactNode) => renderToStaticMarkup(<I18nProvider>{node}</I18nProvider>);

describe("statusKey", () => {
  // The worker reports `ready` before the empty paths clear the example, so every stage
  // it sends must name a message, or the live region announces the raw key.
  it.each(["runtime", "deps", "wheel", "seed", "ready"])(
    "names a message for stage %s on every way",
    (stage) => {
      for (const way of ["example", "empty", "import"] as const) {
        expect(Object.keys(en)).toContain(statusKey(stage, way));
      }
    },
  );

  it("says an empty household is being prepared until the example is gone", () => {
    expect(statusKey("seed", "empty")).toBe("demo.gate.loading.empty");
    expect(statusKey("ready", "import")).toBe("demo.gate.loading.empty");
  });
});

describe("GateActions", () => {
  const ways = ["Try the example", "Start with my own numbers", "Import from a budget app"];

  it("offers every way again after a failed boot", () => {
    const html = render(<GateActions failure="boot" loading={false} onStart={() => {}} />);
    expect(html).toContain("cdn.jsdelivr.net");
    for (const way of ways) expect(html).toContain(way);
  });

  it("does not blame the connection when clearing the example failed", () => {
    const html = render(<GateActions failure="reset" loading={false} onStart={() => {}} />);
    expect(html).not.toContain("cdn.jsdelivr.net");
    expect(html).toContain('role="alert"');
    for (const way of ways) expect(html).toContain(way);
  });
});

describe("clearExample", () => {
  // The worker client notes every response before the gate sees it; this stands in for it.
  const fakeWorker =
    (deleteStatus: number) =>
    async (method: string, path: string): Promise<Response> => {
      const status = method === "GET" ? 200 : deleteStatus;
      noteResponse(method, path, status);
      return new Response(method === "GET" ? JSON.stringify([{ id: 1 }]) : null, { status });
    };

  it("leaves nothing to export when the reset fails", async () => {
    await expect(clearExample(fakeWorker(500))).rejects.toThrow("DELETE household 1: 500");
    // The visitor has edited nothing: no banner, no prompt on reload.
    expect(isUnsaved()).toBe(false);
  });

  it("leaves nothing to export when the reset succeeds", async () => {
    await clearExample(fakeWorker(204));
    expect(isUnsaved()).toBe(false);
  });
});
