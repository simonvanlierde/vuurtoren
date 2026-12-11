import { expect, type Page, test } from "@playwright/test";

/** Every `/api/...` request, as "METHOD path" without the query string. In the browser
 * build one Pyodide worker serves these one at a time, so a repeated GET queues ahead of
 * the first chart. */
function recordApi(page: Page): string[] {
  const seen: string[] = [];
  page.on("request", (req) => {
    const url = new URL(req.url());
    if (url.pathname.startsWith("/api/")) seen.push(`${req.method()} ${url.pathname}`);
  });
  return seen;
}

const count = (seen: string[], call: string) => seen.filter((s) => s === call).length;

test("the first Plan load fetches each GET once", async ({ page }) => {
  const seen = recordApi(page);
  await page.goto("/#plan");
  await expect(page.getByRole("group", { name: /^Net worth from/ })).toBeVisible({
    timeout: 20_000,
  });
  await page.waitForLoadState("networkidle");

  const gets = seen.filter((s) => s.startsWith("GET "));
  const repeated = gets.filter((s, i) => gets.indexOf(s) !== i);
  expect(repeated, `all GETs: ${gets.join(", ")}`).toEqual([]);
  expect(count(seen, "GET /api/households")).toBe(1);
});

test("Refresh prices refetches the projection Plan shows", async ({ page }) => {
  // Refreshing for real would reach a quote provider; the server's answer does not matter
  // here, only what the client invalidates after it.
  await page.route("**/api/refresh-prices**", (route) => route.fulfill({ json: [] }));
  const seen = recordApi(page);
  // The deterministic baseline only: the Monte Carlo bands' own request carries n_runs.
  let baselines = 0;
  page.on("request", (req) => {
    if (req.url().endsWith("/api/project") && req.postDataJSON().n_runs === undefined) baselines++;
  });

  await page.goto("/#plan");
  const chart = page.getByRole("group", { name: /^Net worth from/ });
  await expect(chart).toHaveAccessibleName(/Monte Carlo median/, { timeout: 20_000 });
  expect(baselines).toBe(1);

  await page.goto("/#today");
  await page.getByRole("button", { name: "Refresh prices" }).click();
  await expect.poll(() => count(seen, "POST /api/refresh-prices")).toBe(1);

  await page.goto("/#plan");
  await expect.poll(() => baselines).toBe(2);
});
