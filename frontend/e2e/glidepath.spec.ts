import { expect, test } from "@playwright/test";

type Scenario = {
  id: number;
  name: string;
  overrides: { added_milestones: { on_date: string; params: { equity_share: string } }[] };
};

// The seeded household has no bond account, and a glide needs both sides, so the spec
// adds one and removes everything it made: the other specs share this database.
test("the glidepath template creates a glide and its no-glide twin", async ({ page, request }) => {
  const [household] = (await (await request.get("/api/households")).json()) as { id: number }[];
  const bond = (await (
    await request.post("/api/accounts", {
      data: {
        household_id: household.id,
        name: "Bond tracker",
        kind: "bond",
        tax_treatment: "nl.box3_investment",
        manual_value: "20000",
      },
    })
  ).json()) as { id: number };
  const glideName = "Glidepath 80% → 40,5%, 5 yrs from 2035-01";
  const flatName = "No glide 80%, 5 yrs from 2035-01";
  const created: number[] = [];

  try {
    await page.goto("/#scenarios");
    await page.getByRole("tab", { name: "Templates" }).click();
    const section = page.getByRole("region", { name: "Glidepath" });
    const add = section.getByRole("button", { name: "Add glidepath scenarios" });
    await expect(section.getByLabel("Equity at start %")).not.toHaveValue("");
    await section.getByLabel("Equity at start %").fill("80");
    await section.getByLabel("Equity at end %").fill("40,5");
    await section.getByLabel("Over (years)").fill("5");

    // A past start is refused before it can become a scenario the engine rejects.
    await section.getByLabel("Month").fill("2020-01");
    await expect(add).toBeDisabled();
    await expect(section.getByLabel("Month")).toHaveAccessibleDescription(
      "This start is in the past. Pick this month or later.",
    );

    await section.getByLabel("Month").fill("2035-01");
    await add.click();

    await expect
      .poll(async () => {
        const all = (await (await request.get("/api/scenarios")).json()) as Scenario[];
        return all.map((s) => s.name);
      })
      .toEqual(expect.arrayContaining([glideName, flatName]));
    const scenarios = (await (await request.get("/api/scenarios")).json()) as Scenario[];
    const glide = scenarios.find((s) => s.name === glideName);
    for (const s of scenarios) if (s.name === glideName || s.name === flatName) created.push(s.id);
    const shares = glide?.overrides.added_milestones.map((m) => m.params.equity_share);
    expect(shares).toEqual(["0.800", "0.721", "0.642", "0.563", "0.484", "0.405"]);
    expect(glide?.overrides.added_milestones.at(-1)?.on_date).toBe("2040-01-01");

    // The same glide again adds nothing, and says so.
    await add.click();
    await expect(section.getByRole("status")).toContainText(glideName);

    // The glide projects: tick it in the picker and the engine accepts every rebalance.
    const projected = page.waitForResponse(
      (r) =>
        r.url().endsWith("/api/project") &&
        (r.request().postDataJSON() as { scenario_id?: number }).scenario_id === glide?.id,
    );
    await page.getByRole("checkbox", { name: glideName }).check();
    expect((await projected).status()).toBe(200);
  } finally {
    for (const id of created) await request.delete(`/api/scenarios/${id}`);
    await request.delete(`/api/accounts/${bond.id}`);
  }
});
