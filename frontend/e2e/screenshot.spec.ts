import { readFile } from "node:fs/promises";
import { expect, test } from "@playwright/test";
import { port } from "../playwright.config";

// The README hero shows the browser demo's household, at the FI month the native
// projection pins (tests/test_demo_household.py). demo.json is written for the fixture's
// year, so with the page clock on the fixture's day it imports unshifted.
const expected = JSON.parse(
  await readFile(new URL("../../tests/demo_household.expected.json", import.meta.url), "utf8"),
) as { today: string; fi_month: string };
const demo = JSON.parse(
  await readFile(new URL("../../src/vuurtoren/demo.json", import.meta.url), "utf8"),
);

// The empty first-run server: import fills only an empty database.
test.use({ baseURL: `http://127.0.0.1:${port + 1}` });

test("capture README hero", async ({ page, request }) => {
  test.skip(!process.env.SCREENSHOT, "set SCREENSHOT=1 to capture");
  test.setTimeout(90_000);
  const imported = await request.post("/api/import", { data: demo });
  expect(imported.status()).toBe(201);
  const [household] = await (await request.get("/api/households")).json();
  try {
    await page.setViewportSize({ width: 1280, height: 920 });
    // Reduced motion draws the beam and the FI rule in their final state.
    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.clock.setFixedTime(new Date(`${expected.today}T12:00:00`));
    await page.goto("/#plan");

    const [year, month] = expected.fi_month.split("-").map(Number);
    const fi = new Intl.DateTimeFormat("en-US", {
      year: "numeric",
      month: "long",
      timeZone: "UTC",
    }).format(Date.UTC(year, month - 1, 1));
    await expect(page.getByText(fi, { exact: true }).first()).toBeVisible({ timeout: 30_000 });

    // The composition lens draws no Monte Carlo beam: the net-worth curve is the subject.
    const chart = page.getByRole("group", { name: /^Net worth from/ });
    await expect(chart.locator('path[stroke-width="2.5"]')).toHaveAttribute("d", /^M/);
    await page.evaluate(() => document.fonts.ready);
    await page.screenshot({ path: "../docs/assets/plan.png", fullPage: false });
  } finally {
    await request.delete(`/api/households/${household.id}/all`);
  }
});
