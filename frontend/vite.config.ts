/// <reference types="vitest/config" />
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import path from "node:path";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig, type Plugin } from "vite";

// One service, one origin: the build lands in src/vuurtoren/static/,
// which FastAPI mounts directly. `pnpm dev` proxies /api to the port
// uvicorn listens on (VUURTOREN_PORT, default 8000) so the browser never sees a second origin.
// GitHub Pages serves a project site under /<repo>/, so the deploy workflow passes that
// path as VITE_BASE (from actions/configure-pages). Defaults to "/" for a root/custom-domain
// site. import.meta.env.BASE_URL then carries it to the worker for its /pyodide/* fetches.
// `||`, not `??`: an empty VUURTOREN_PORT means the default.
const apiPort = Number(process.env.VUURTOREN_PORT || 8000);
if (!Number.isInteger(apiPort)) {
  throw new Error(`VUURTOREN_PORT must be an integer, got ${process.env.VUURTOREN_PORT}`);
}
const rawBase = process.env.VITE_BASE || "/";
const base = rawBase.endsWith("/") ? rawBase : `${rawBase}/`;

// Platforms cache a preview by image URL, so the card URL carries the PNG's hash.
const ogVersion = createHash("sha256")
  .update(readFileSync("public/og.png"))
  .digest("hex")
  .slice(0, 8);
const ogCardVersion: Plugin = {
  name: "og-card-version",
  transformIndexHtml: (html: string) => html.replace('/og.png"', `/og.png?v=${ogVersion}"`),
};

// The CSP in index.html allows the compiled wheels only from this release's CDN path; the
// version comes from the installed package, the same source the build script stages from.
const pyodideVersion = JSON.parse(
  readFileSync("node_modules/pyodide/package.json", "utf8"),
).version;
const pyodideCsp: Plugin = {
  name: "pyodide-csp-version",
  transformIndexHtml: (html: string) => html.replaceAll("__PYODIDE_VERSION__", pyodideVersion),
};

export default defineConfig({
  base,
  plugins: [react(), tailwindcss(), ogCardVersion, pyodideCsp],
  resolve: {
    alias: { "@": path.resolve(import.meta.dirname, "./src") },
  },
  build: {
    outDir: "../src/vuurtoren/static",
    emptyOutDir: true,
  },
  // The Pyodide worker is an ES module (it imports pyodide + boot.py?raw), so it needs
  // code-splitting — not the default iife worker format. Harmless for the server build.
  worker: { format: "es" },
  server: {
    proxy: {
      "/api": `http://127.0.0.1:${apiPort}`,
    },
  },
  test: {
    // Vitest for pure helpers — no jsdom, no component framework. A .tsx test
    // renders through `react-dom/server`, which needs no DOM: enough to assert the markup
    // a field emits, not enough to click anything (that is Playwright's job).
    environment: "node",
    include: ["src/**/*.test.ts", "src/**/*.test.tsx"],
  },
});
