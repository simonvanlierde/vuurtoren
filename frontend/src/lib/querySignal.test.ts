/** In the browser build, `pyodide/client.ts` drops a queued request whose React Query
 * `signal` has aborted, so a superseded projection never runs. That works only if every
 * `queryFn` hands its `signal` to `apiGet`/`apiPost`; nothing type-checks that, because
 * the parameter is optional. This reads every source file that has a `queryFn` and checks each one. */
import { globSync, readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const srcDir = new URL("..", import.meta.url).pathname;
const sources = globSync("**/*.{ts,tsx}", { cwd: srcDir })
  .filter((file) => !/\.(test|gen)\.tsx?$/.test(file))
  .map((file) => ({ file, source: readFileSync(`${srcDir}${file}`, "utf8") }))
  .filter(({ source }) => source.includes("queryFn"));

/** The argument list of the first `apiGet<...>(` / `apiPost<...>(` call in `text`. */
function firstCallArgs(text: string): string | undefined {
  const start = text.search(/api(Get|Post)<[^(]*>\(/);
  if (start < 0) return undefined;
  const open = text.indexOf("(", start);
  let depth = 0;
  for (let i = open; i < text.length; i++) {
    if (text[i] === "(") depth++;
    else if (text[i] === ")" && --depth === 0) return text.slice(open + 1, i);
  }
  return undefined;
}

const queryFns = sources.flatMap(({ file, source }) =>
  source
    .split("queryFn:")
    .slice(1)
    .map((fn) => ({ file, fn })),
);

describe("every queryFn passes its signal", () => {
  it("finds the hooks", () => {
    expect(queryFns.length).toBeGreaterThan(10);
  });

  queryFns.forEach(({ file, fn }, i) => {
    const args = firstCallArgs(fn);
    it(`${file} queryFn #${i + 1}: ${args?.split(",")[0]}`, () => {
      expect(fn.trimStart()).toMatch(/^\(\{ signal \}/);
      expect(args?.trim().replace(/,$/, "").trim()).toMatch(/(^|,)\s*signal$/);
    });
  });
});
