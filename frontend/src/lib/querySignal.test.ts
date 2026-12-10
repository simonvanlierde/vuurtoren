/** In the browser build, `pyodide/client.ts` drops a queued request whose React Query
 * `signal` has aborted, so a superseded projection never runs. That works only if every
 * `queryFn` hands its `signal` to `apiGet`/`apiPost`; nothing type-checks that, because
 * the parameter is optional. This reads the hooks' source and checks each one. */
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const source = readFileSync(new URL("./api.ts", import.meta.url), "utf8");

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

const queryFns = source.split("queryFn:").slice(1);

describe("every queryFn passes its signal", () => {
  it("finds the hooks", () => {
    expect(queryFns.length).toBeGreaterThan(10);
  });

  queryFns.forEach((fn, i) => {
    const args = firstCallArgs(fn);
    it(`queryFn #${i + 1}: ${args?.split(",")[0]}`, () => {
      expect(fn.trimStart()).toMatch(/^\(\{ signal \}/);
      expect(args?.trim().replace(/,$/, "").trim()).toMatch(/(^|,)\s*signal$/);
    });
  });
});
