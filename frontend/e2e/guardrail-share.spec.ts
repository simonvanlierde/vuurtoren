import { expect, test } from "@playwright/test";

const realTerms = "Show in today's euros";

test("an old link without real opens in today's euros", async ({ page }) => {
  await page.goto("/#swr=0.04");
  await expect(page.getByText("In today's euros", { exact: true }).first()).toBeVisible({
    timeout: 30_000,
  });
  await page.getByText("Display and sharing").click();
  await expect(page.getByRole("checkbox", { name: realTerms })).toBeChecked();
});

test("a link that says real=0 opens in euros of each year, and shares it on", async ({
  context,
  page,
}) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await page.goto("/#real=0");
  await expect(page.getByRole("checkbox", { name: realTerms })).not.toBeChecked();
  await expect(page.getByText("In euros of the year shown", { exact: true }).first()).toBeVisible({
    timeout: 30_000,
  });
  await page.getByRole("button", { name: "Share this view" }).click();
  const url = await page.evaluate(() => navigator.clipboard.readText());
  expect(new URL(url).hash).toContain("real=0");
});

test("a copied Plan link restores the spending guardrail", async ({ context, page }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await page.goto("/#real=1");
  // Wait for the plan: the rail re-renders while it loads and detached the summary once.
  await expect(page.getByText("In today's euros", { exact: true }).first()).toBeVisible({
    timeout: 30_000,
  });
  // Today's euros is the default, so the display-and-sharing fold starts closed.
  await page.getByText("Display and sharing").click();
  await page.getByRole("checkbox", { name: "Spending guardrail" }).check();
  const band = "Cut when the withdrawal rate rises by";
  const cut = "Cut spending by";
  await page.getByRole("slider", { name: band }).press("ArrowRight");
  await page.getByRole("slider", { name: cut }).press("ArrowLeft");
  await page.getByRole("button", { name: "Share this view" }).click();
  await expect(page.getByText(/^Copied/)).toBeVisible();

  const url = await page.evaluate(() => navigator.clipboard.readText());
  const shared = await context.newPage();
  await shared.goto(url);
  await expect(shared.getByRole("checkbox", { name: "Spending guardrail" })).toBeChecked();
  await expect(shared.getByRole("slider", { name: band })).toHaveValue("0.201");
  await expect(shared.getByRole("slider", { name: cut })).toHaveValue("0.099");
});
