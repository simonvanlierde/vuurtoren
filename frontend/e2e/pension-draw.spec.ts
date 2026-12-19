import { expect, test } from "@playwright/test";
import { expectNoViolations } from "./axe";

test("the rail's pension draw order reaches the projection and resets", async ({ page }) => {
  await page.goto("/#plan");
  const order = page.getByLabel("Draw pension and lijfrente");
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
