import { expect, test } from "@playwright/test";
import type { RetirementResult } from "../src/lib/api";
import { expectNoViolations } from "./axe";

// The early-retirement report: the solver's date, then the plan as it is against the plan
// with work stopping then. The solver's answer is fixed here (it is a bisection over
// thousands of paths, and tests/test_api.py covers it); the two projections run for real.
test("an early-retirement report prints the date found and both plans", async ({
  page,
  request,
}) => {
  test.setTimeout(90_000);
  await page.addInitScript(() => {
    (window as unknown as { printed: number }).printed = 0;
    window.print = () => {
      (window as unknown as { printed: number }).printed += 1;
    };
  });
  const retireYear = new Date().getFullYear() + 10;
  await page.route("**/api/retirement", (route) =>
    route.fulfill({
      json: {
        retire_date: `${retireYear}-01-01`,
        achieved: 0.871,
        fi_date: null,
        converged: true,
      } satisfies RetirementResult,
    }),
  );
  // The seeded salary has no owner, so there is nothing to retire from: add one.
  const [household] = await (await request.get("/api/households")).json();
  const [alex] = await (await request.get("/api/people")).json();
  const created = await request.post("/api/cash-flows", {
    data: {
      household_id: household.id,
      owner_person_id: alex.id,
      label: "Report check salary",
      amount_monthly: "3000.00",
      kind: "income",
    },
  });
  expect(created.ok()).toBe(true);
  const flow = await created.json();
  try {
    await page.goto("/#plan");
    await page.getByRole("tab", { name: "Early retirement" }).click();
    const retired = page.waitForRequest(
      (r) =>
        r.url().endsWith("/api/project") &&
        r.postDataJSON()?.retire?.at_date === `${retireYear}-01-01`,
    );
    await page.getByRole("button", { name: "Run", exact: true }).click();
    const body = (await retired).postDataJSON();
    // The plan the solver ran on, without its own fields, which /api/project refuses.
    expect(body.probability).toBeUndefined();
    expect(body.retire.person_ids.length).toBeGreaterThan(0);

    const print = page.getByRole("button", { name: "Print decision report" });
    await expect(print).toBeEnabled({ timeout: 30_000 });
    await print.click();
    expect(await page.evaluate(() => (window as unknown as { printed: number }).printed)).toBe(1);

    const report = page.getByRole("article", { name: "Decision report" });
    await expect(report).toBeHidden();
    await page.emulateMedia({ media: "print" });
    await expect(report).toBeVisible();
    await expect(report.getByRole("heading", { level: 2 })).toHaveText("When can we stop working?");
    await expect(report).toContainText(`January ${retireYear}`);
    await expect(report).toContainText("In 871 of 1.000 simulated market paths (87,1%)");
    await expect(report).toContainText("In today's euros");
    const headers = report.getByRole("table").getByRole("columnheader");
    await expect(headers).toHaveText([
      "Year",
      "Plan as it is",
      `Stop in January ${retireYear}`,
      "Difference",
    ]);
    await expect(report).toContainText("Tax figures");
    await expect(
      report.getByRole("heading", { name: "What the plan does not cover" }),
    ).toBeVisible();
    await expect(page.getByRole("navigation", { name: /./ }).first()).toBeHidden();
    await expectNoViolations(page);
  } finally {
    await request.delete(`/api/cash-flows/${flow.id}`);
  }
});

test("a new residual unit starts from zero, and a percentage stops at 100", async ({ page }) => {
  await page.goto("/#plan");
  await page.getByRole("tab", { name: "Early retirement" }).click();
  const amount = page.locator("#retire-residual");
  await amount.fill("500");
  await page.getByRole("combobox", { name: "Afterwards I earn" }).selectOption("pct_salary");
  // 500 euros is not 500 % of a salary.
  await expect(amount).toHaveValue("0");
  await expect(amount).toHaveAttribute("max", "100");
  // The request clamps 150 to 100 %, so the box must say 100 too.
  await amount.fill("150");
  await amount.blur();
  await expect(amount).toHaveValue("100");
});
