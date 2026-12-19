import { fileURLToPath } from "node:url";
import { expect, test } from "@playwright/test";

const FIXTURE = fileURLToPath(
  new URL("../../tests/fixtures/actual-lighthouse-keepers.zip", import.meta.url),
);

// The Actual import runs in the worker like every other route: the zip travels as base64
// in the request body, and nothing leaves the site.
test("an Actual export is previewed, mapped and imported in wasm", async ({ page, baseURL }) => {
  test.setTimeout(400_000);
  await page.goto("/#settings");
  await page.getByRole("button", { name: /start the demo/i }).click();
  await expect(page.getByLabel("Name", { exact: true })).not.toHaveValue("", { timeout: 150_000 });

  const hosts = new Set<string>();
  page.context().on("request", (r) => {
    const url = new URL(r.url());
    if (url.protocol.startsWith("http")) hosts.add(url.host);
  });
  await page.getByLabel("Choose an Actual export…").setInputFiles(FIXTURE);

  const action = (name: string) =>
    page.getByRole("combobox", { name: `Import as: ${name}`, exact: true });
  await expect(action("Harbour Current")).toHaveValue("new", { timeout: 60_000 });
  await expect(page.getByRole("table", { name: "Accounts in the Actual export" })).toBeVisible();
  await expect(action("Old Rowing Club")).toHaveValue("skip");
  await expect(page.getByText(/Average over \d+ complete months, January 2026 to/)).toBeVisible();
  await expect(page.getByText(/Not imported: single transactions/)).toBeVisible();

  // Update, new, skip: one of each.
  await action("Harbour Current").selectOption({ index: 2 });
  await page
    .getByRole("combobox", { name: "Tax treatment: Tidewater Index Fund" })
    .selectOption("nl.box3_investment");
  await action("Gull Savings").selectOption("skip");
  // The update target is gone from the other rows' pickers.
  const target = await action("Harbour Current").inputValue();
  await expect(action("Gull Savings").locator(`option[value="${target}"]`)).toHaveCount(0);
  await page
    .getByRole("radio", { name: /One expense flow for the total \(€\s?[\d.]+,\d\d per month\)/ })
    .check();
  // The demo household has its own expense flows; the import adds to them.
  await expect(
    page.getByText(
      /You already have \d+ expense flows\. Importing adds these flows alongside them/,
    ),
  ).toBeVisible();
  await page.getByRole("button", { name: "Import", exact: true }).click();

  await expect(
    page.getByText(
      /^Imported: 1 new account, 1 updated, 1 expense flow, \d+ months of actual spending\.$/,
    ),
  ).toBeVisible({ timeout: 30_000 });
  // An import is a write the visitor has not exported yet.
  await expect(page.getByText(/Unsaved changes: export them/)).toBeVisible();
  expect([...hosts].filter((h) => h !== new URL(baseURL ?? "").host)).toEqual([]);

  await page.evaluate(() => {
    window.location.hash = "#today";
  });
  await expect(page.getByText("Tidewater Index Fund").first()).toBeVisible({ timeout: 20_000 });

  // Each imported month stands beside the plan's expense flows for that month.
  await page.evaluate(() => {
    window.location.hash = "#flows";
  });
  const months = page.getByRole("table", { name: "Plan against actual" });
  await expect(months).toBeVisible({ timeout: 20_000 });
  const january = months.getByRole("row", { name: /^January 2026/ });
  await expect(january.getByRole("cell")).toHaveCount(4);
  await expect(january).toContainText(/€\s?[\d.]+,\d\d/);
});
