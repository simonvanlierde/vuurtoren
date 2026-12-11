import { readFile } from "node:fs/promises";
import { expect, test } from "@playwright/test";

// The browser build's parity probe: the demo household shows the FI month the native
// projection pins (tests/test_demo_household.py, one shared fixture), and it tells a whole
// story — two scenarios, and a pot spent down after they stop working.
const expected = JSON.parse(
  await readFile(new URL("../../tests/demo_household.expected.json", import.meta.url), "utf8"),
) as { today: string; fi_month: string };

test("the demo household retires, draws down and shows the natively pinned FI month", async ({
  page,
}) => {
  test.setTimeout(240_000);
  // The worker shifts the demo by the real year, and Playwright's clock does not reach
  // workers, so pin only the page (the projection start) to the fixture's day, this year.
  // NOTE: the page clock is pinned and the worker reads real time, so a run that straddles
  // New Year shifts the two by different years and can fail.
  const fixture = new Date(`${expected.today}T12:00:00`);
  const year = new Date().getFullYear();
  await page.clock.setFixedTime(new Date(year, fixture.getMonth(), fixture.getDate(), 12));

  await page.goto("/#real=1");
  await page.getByRole("button", { name: /start the demo/i }).click();

  const [fiYear, fiMonth] = expected.fi_month.split("-").map(Number);
  const shift = year - fixture.getFullYear();
  const fi = new Intl.DateTimeFormat("en-US", {
    year: "numeric",
    month: "long",
    timeZone: "UTC",
  }).format(Date.UTC(fiYear + shift, fiMonth - 1, 1));
  await expect(page.getByText(fi, { exact: true }).first()).toBeVisible({ timeout: 150_000 });

  // In today's euros (#real=1) the net worth at the horizon is below its peak.
  const download = page.waitForEvent("download");
  await page.getByRole("button", { name: "Download CSV" }).first().click();
  const rows = (await readFile(await (await download).path(), "utf8")).trim().split(/\r?\n/);
  const column = rows[0].split(",").indexOf("net_worth_eur_real");
  const netWorth = rows.slice(1).map((r) => Number(r.split(",")[column]));
  expect(netWorth.at(-1)).toBeLessThan(Math.max(...netWorth));

  await page.getByRole("tab", { name: "Scenarios" }).click();
  for (const name of ["Basis", "Eerder stoppen"]) {
    await expect(page.getByRole("checkbox", { name })).toBeVisible();
  }

  // Its Retire milestones complete the last step, so Today shows no Getting started card.
  // The plan already loaded the milestones, and the query cache keeps them for Today.
  await page.evaluate(() => {
    window.location.hash = "#today";
  });
  await expect(page.locator("dd.text-3xl").first()).toHaveText(/[1-9]/, { timeout: 20_000 });
  await expect(page.getByRole("heading", { name: "Getting started" })).toHaveCount(0);
});
