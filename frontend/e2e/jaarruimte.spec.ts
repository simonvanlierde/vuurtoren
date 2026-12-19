import { expect, test } from "@playwright/test";
import { expectNoViolations } from "./axe";

test("a contribution into a lijfrente shows its owner's jaarruimte", async ({ page }) => {
  await page.goto("/#flows");
  await page.getByRole("button", { name: "+ cash flow" }).click();
  await page.getByLabel("Kind").selectOption({ label: "Contribution" });
  const room = page.getByText("Jaarruimte for this lijfrente's owner", { exact: false });
  await expect(room).toBeHidden();

  // The example household's pension fund, which the seed gives to Alex.
  await page.getByLabel("Target account").selectOption({ label: "Pension fund" });
  await expect(room).toBeVisible({ timeout: 30_000 });
  const year = new Date().getFullYear();
  await expect(page.getByRole("term").filter({ hasText: String(year) })).toBeVisible();
  await expectNoViolations(page);
});
