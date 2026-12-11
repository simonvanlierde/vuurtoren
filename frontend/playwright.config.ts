import { defineConfig } from "@playwright/test";

// E2E_PORT serves the seeded household, E2E_PORT+1 the empty first-run one. A server
// already on either port is an error unless E2E_REUSE=1: reusing it would silently test
// whatever checkout started it.
// `||`, not `??`: an empty E2E_PORT means the default, not port 0.
export const port = Number(process.env.E2E_PORT || 8123);
if (!Number.isInteger(port))
  throw new Error(`E2E_PORT must be an integer, got ${process.env.E2E_PORT}`);
const reuseExistingServer = process.env.E2E_REUSE === "1";

// The smoke test and the first-run onboarding path share
// this config. Both build the frontend into the FastAPI static mount and serve it
// from a throwaway SQLite DB — the exact production shape, no Vite dev server
// involved. `locale: "en-US"` pins every spec to the English dictionary regardless
// of the host's own locale, since accessible names below are English strings.
export default defineConfig({
  testDir: "e2e",
  // One worker everywhere: the specs edit and restore one seeded household on one server.
  workers: 1,
  projects: [
    { name: "chromium", use: { browserName: "chromium" } },
    ...(["firefox", "webkit"] as const).map((browserName) => ({
      name: browserName,
      use: { browserName },
      testMatch: [
        "**/smoke.spec.ts",
        "**/settings-save.spec.ts",
        "**/responsive.spec.ts",
        "**/forced-colors.spec.ts",
      ],
    })),
  ],
  use: { baseURL: `http://127.0.0.1:${port}`, locale: "en-US" },
  webServer: [
    {
      command: `pnpm build && cd .. && VUURTOREN_SMOKE_PORT=${port} uv run python scripts/smoke_server.py`,
      url: `http://127.0.0.1:${port}/api/households`,
      reuseExistingServer,
      timeout: 180_000,
    },
    {
      // No build of its own: VUURTOREN_SMOKE_WAIT polls for the sibling's dist.
      command: `cd .. && VUURTOREN_SMOKE_WAIT=1 VUURTOREN_SMOKE_EMPTY=1 VUURTOREN_SMOKE_PORT=${port + 1} uv run python scripts/smoke_server.py`,
      url: `http://127.0.0.1:${port + 1}/api/households`,
      reuseExistingServer,
      timeout: 180_000,
    },
  ],
});
