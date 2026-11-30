import { expect, test } from "@playwright/test";

test("a copied Plan link restores the spending guardrail", async ({ context, page }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await page.goto("/#real=1");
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
