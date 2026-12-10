/** The browser build installs wheels.json: uv.lock's pure-Python wheels, served from the
 * site at uv.lock's versions, plus the compiled packages this Pyodide release bundles.
 * These checks fail when a named package has no pure-Python wheel in uv.lock, or when a
 * dependency arrives that neither source covers, which would otherwise be missing at boot. */
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import pyodideLock from "../../node_modules/pyodide/pyodide-lock.json";
import pins from "./wheels.json";

const uvLock = readFileSync(new URL("../../../uv.lock", import.meta.url), "utf8");
const blocks = new Map(
  uvLock
    .split("\n[[package]]\n")
    .slice(1)
    .map((b) => [/^name = "([^"]+)"/.exec(b)?.[1] ?? "", b]),
);
const lockDeps = (name: string): string[] => {
  const deps = /^dependencies = \[\n([\s\S]*?)\n\]/m.exec(blocks.get(name) ?? "")?.[1] ?? "";
  return (
    [...deps.matchAll(/\{ name = "([^"]+)"(?:, marker = "([^"]+)")?/g)]
      // A `python_full_version < 'X.Y'` marker holds only if X.Y is past this Pyodide's
      // Python 3.14. Any other marker is kept, which errs toward checking too much.
      .filter((m) => {
        const below = /python_full_version < '(\d+)\.(\d+)'/.exec(m[2] ?? "");
        return !below || Number(below[1]) * 100 + Number(below[2]) > 314;
      })
      .map((m) => m[1])
  );
};
const bundled = pyodideLock.packages as Record<string, { version: string; depends: string[] }>;

describe("browser build wheels", () => {
  it.each(pins.pypi)("finds a pure-Python wheel for %s in uv.lock", (name) => {
    expect(blocks.get(name)).toMatch(/-py3-none-any\.whl"/);
  });

  it.each(pins.pyodide)("takes %s from this Pyodide release", (name) => {
    expect(bundled[name]).toBeDefined();
  });

  it("covers every runtime dependency, so nothing comes from PyPI", () => {
    // uvicorn and alembic are server-only; the browser lockfile excludes their dependencies.
    const seen = new Set<string>();
    const queue = lockDeps("vuurtoren").filter((n) => n !== "uvicorn" && n !== "alembic");
    while (queue.length > 0) {
      const name = queue.shift() as string;
      if (seen.has(name)) continue;
      seen.add(name);
      if (pins.pypi.includes(name)) queue.push(...lockDeps(name));
    }
    const installed = new Set<string>(pins.pypi);
    const bundledQueue = [...pins.pyodide];
    while (bundledQueue.length > 0) {
      const name = bundledQueue.shift() as string;
      if (installed.has(name)) continue;
      installed.add(name);
      bundledQueue.push(...(bundled[name]?.depends ?? []));
    }
    const uncovered = [...seen].filter((n) => !installed.has(n));
    expect(uncovered).toEqual([]);
  });

  it("leaves no version pin in the worker", () => {
    const worker = readFileSync(new URL("./worker.ts", import.meta.url), "utf8");
    expect(worker).not.toMatch(/"[a-z-]+==[\d.]+"/);
  });
});
