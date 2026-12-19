import { expect, test } from "@playwright/test";
import { expectNoViolations } from "./axe";

// The rent-vs-buy template end to end: make its scenarios, set two against each other,
// and print. The report is the only thing on paper; the app around it is not.
test("a decision report prints the comparison and hides the app", async ({ page, request }) => {
  // Four scenario projections and an axe pass: more than the default 30 s on a slow runner.
  test.setTimeout(90_000);
  // window.print() opens a dialog; count the calls instead.
  await page.addInitScript(() => {
    (window as unknown as { printed: number }).printed = 0;
    window.print = () => {
      (window as unknown as { printed: number }).printed += 1;
    };
  });
  const created: number[] = [];
  try {
    await page.goto("/#scenarios");
    await page.getByRole("tab", { name: "Templates" }).click();
    const section = page.getByRole("region", { name: "Rent vs buy" });
    await section.getByRole("button", { name: "Add rent-vs-buy scenarios" }).click();
    await expect
      .poll(async () => {
        const all = (await (await request.get("/api/scenarios")).json()) as {
          name: string;
        }[];
        return all.filter((s) => /^(Buy|Stay renting|Rent nicer)/.test(s.name)).length;
      })
      .toBe(4);
    const all = (await (await request.get("/api/scenarios")).json()) as {
      id: number;
      name: string;
    }[];
    for (const s of all) if (/^(Buy|Stay renting|Rent nicer)/.test(s.name)) created.push(s.id);
    const stay = all.find((s) => s.name.startsWith("Stay renting"))?.name ?? "";

    const print = page.getByRole("button", { name: "Print decision report" });
    await page.getByRole("checkbox", { name: stay }).check();
    await page.getByRole("checkbox", { name: "Buy €360k" }).check();
    await page.getByRole("checkbox", { name: "Buy €500k" }).check();
    // Three options are not one decision: the button says why it waits.
    await expect(print).toBeDisabled();
    await expect(print).toHaveAccessibleDescription(/one or two scenarios/);
    await page.getByRole("checkbox", { name: "Buy €500k" }).uncheck();
    await expect(print).toBeEnabled({ timeout: 30_000 });
    await print.click();
    expect(await page.evaluate(() => (window as unknown as { printed: number }).printed)).toBe(1);

    const report = page.getByRole("article", { name: "Decision report" });
    await expect(report).toBeHidden();
    await expect(page.getByRole("navigation", { name: /./ }).first()).toBeVisible();

    await page.emulateMedia({ media: "print" });
    await expect(report).toBeVisible();
    // The picker lists scenarios in the order they were saved, which the four parallel
    // creates leave open: either option may come first.
    const question = report.getByRole("heading", { level: 2 });
    await expect(question).toHaveText(/^.+ or .+\?$/);
    await expect(question).toContainText(stay);
    await expect(question).toContainText("Buy €360k");
    await expect(report).toContainText("Made on");
    await expect(report).toContainText("In today's euros");
    const headers = report.getByRole("table").getByRole("columnheader");
    await expect(headers).toHaveCount(4);
    await expect(headers.first()).toHaveText("Year");
    await expect(headers.last()).toHaveText("Difference");
    await expect(report.getByRole("table")).toContainText(stay);
    await expect(report).toContainText("Inflation");
    await expect(
      report.getByRole("heading", { name: "What the plan does not cover" }),
    ).toBeVisible();
    // The app chrome is not on paper.
    await expect(page.getByRole("navigation", { name: /./ }).first()).toBeHidden();
    await expect(page.getByRole("button", { name: "Print decision report" })).toBeHidden();
    await expectNoViolations(page);
  } finally {
    for (const id of created) await request.delete(`/api/scenarios/${id}`);
  }
});
