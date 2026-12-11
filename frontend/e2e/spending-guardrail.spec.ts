import { expect, test } from "@playwright/test";
import { expectNoViolations } from "./axe";
import { saveNewMilestone } from "./milestones";

// The guardrail sleeps while income covers spending, and the example's salary never
// stops. An income change to zero makes the household draw down, so the Monte Carlo
// runs have a withdrawal rate to guard and the Uncertainty lens reports the cuts.
test("the spending guardrail cuts spending in a household that draws down", async ({
  page,
  request,
}) => {
  let milestoneId: number | undefined;
  try {
    await page.goto("/#plan");
    await page.getByRole("tab", { name: "Milestones" }).click();
    await page.getByRole("button", { name: "+ milestone" }).click();
    const drawer = page.getByRole("dialog");
    const label = `Stop working ${Date.now()}`;
    await drawer.getByLabel("Label").fill(label);
    await drawer.getByRole("button", { name: "Income change" }).click();
    await drawer.getByLabel("Date", { exact: true }).fill("2027-01-01");
    await drawer.getByLabel("Cash flow").selectOption({ label: "salary" });
    await drawer.getByLabel("New amount per month (EUR)").fill("0");
    milestoneId = await saveNewMilestone(page, drawer);
    await expect(drawer).not.toBeVisible();

    const guarded = page.waitForRequest(
      (r) =>
        r.url().endsWith("/api/project") &&
        r.postDataJSON()?.assumptions?.spending_rule === "guardrail",
    );
    await page.getByRole("checkbox", { name: "Spending guardrail" }).check();
    await expect(page.getByRole("textbox", { name: "Cut spending by" })).toBeVisible();
    const body = (await guarded).postDataJSON();
    expect(body.assumptions.guardrail_band).toBeCloseTo(0.2);
    expect(body.assumptions.guardrail_cut).toBeCloseTo(0.1);

    await page.getByRole("tab", { name: "Uncertainty" }).click();
    await page.getByRole("tab", { name: "Run controls" }).click();
    await page.getByRole("button", { name: "Run", exact: true }).click();
    await expect(
      page.getByText(/of runs cut spending, for a median of \d+ months each/),
    ).toBeVisible({
      timeout: 60_000,
    });
    await expectNoViolations(page);
  } finally {
    // The other specs share this database; leave it as the seed made it.
    // Soft: a failed cleanup is reported without hiding why the test itself failed.
    if (milestoneId !== undefined)
      expect.soft((await request.delete(`/api/milestones/${milestoneId}`)).ok()).toBeTruthy();
  }
});
