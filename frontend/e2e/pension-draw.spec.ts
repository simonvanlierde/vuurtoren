import { expect, type Page, test } from "@playwright/test";
import { expectNoViolations } from "./axe";

// Wait for the plan: the rail re-renders while it loads and can detach the fold's summary.
async function openPlan(page: Page, hash: string) {
  await page.goto(`/${hash}`);
  await expect(page.getByText("In today's euros", { exact: true }).first()).toBeVisible({
    timeout: 30_000,
  });
}

test("the rail's pension draw order reaches the projection and resets", async ({ page }) => {
  await openPlan(page, "#plan");
  // A set-once setting, so it sits in the rail's fold, which opens closed.
  await page.getByText("Display and sharing").click();
  const order = page.getByLabel("Pension draw order");
  await expect(order).toHaveValue("alongside");

  const last = page.waitForRequest(
    (r) =>
      r.url().endsWith("/api/project") && r.postDataJSON()?.assumptions?.pension_draw === "last",
  );
  await order.selectOption({ label: "After other investments" });
  await last;
  await expectNoViolations(page);

  await page.getByRole("button", { name: "Reset to defaults" }).click();
  await expect(order).toHaveValue("alongside");
});

test("a shared link with a draw order opens the fold on it", async ({ page }) => {
  await openPlan(page, "#draw=first");
  await expect(page.getByLabel("Pension draw order")).toHaveValue("first");
});
