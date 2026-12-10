import { defineConfig } from "@playwright/test";
import { port as e2ePort } from "./playwright.config";

// Isolated from playwright.config.ts (which serves the FastAPI build): the browser build
// is pure static files served by `vite preview`, and its Pyodide cold boot is slow, so it
// gets its own config, testDir, and generous timeouts. Run: pnpm exec playwright test
// --config playwright.pyodide.config.ts
// Port E2E_PORT+2, so it never meets playwright.config.ts's two servers; reuse as there.
const port = e2ePort + 2;
export default defineConfig({
  testDir: "e2e-pyodide",
  workers: process.env.CI ? 1 : undefined,
  projects: [
    { name: "chromium", use: { browserName: "chromium" } },
    ...(["firefox", "webkit"] as const).map((browserName) => ({
      name: browserName,
      use: { browserName },
      testMatch: ["**/pyodide-demo.spec.ts", "**/csp.spec.ts"],
    })),
  ],
  use: { baseURL: `http://127.0.0.1:${port}`, locale: "en-US" },
  timeout: 180_000,
  // The boot pulls the Pyodide runtime from the CDN, so a transient network hiccup can
  // fail it. Retry in CI rather than masking real breakage with continue-on-error.
  retries: process.env.CI ? 2 : 0,
  webServer: {
    command: `pnpm build:browser && pnpm exec vite preview --mode pyodide --host 127.0.0.1 --port ${port} --strictPort`,
    url: `http://127.0.0.1:${port}/`,
    reuseExistingServer: process.env.E2E_REUSE === "1",
    timeout: 300_000,
  },
});
