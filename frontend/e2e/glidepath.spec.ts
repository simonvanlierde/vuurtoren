import { expect, test } from "@playwright/test";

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

  try {
    await page.goto("/#scenarios");
    await page.getByRole("tab", { name: "Templates" }).click();
    const section = page.getByRole("region", { name: "Glidepath" });
    await expect(section.getByLabel("Equity at start %")).not.toHaveValue("");
    await section.getByLabel("Equity at start %").fill("80");
    await section.getByLabel("Equity at end %").fill("40,5");
    await section.getByLabel("Month").fill("2035-01");
    await section.getByLabel("Over (years)").fill("5");
    await section.getByRole("button", { name: "Add glidepath scenarios" }).click();

    await expect
      .poll(async () => {
        const all = (await (await request.get("/api/scenarios")).json()) as { name: string }[];
        return all.map((s) => s.name);
      })
      .toEqual(expect.arrayContaining(["Glidepath 80% → 40,5%", "No glide 80%"]));
    const scenarios = (await (await request.get("/api/scenarios")).json()) as {
      id: number;
      name: string;
      overrides: { added_milestones: { on_date: string; params: { equity_share: string } }[] };
    }[];
    const glide = scenarios.find((s) => s.name === "Glidepath 80% → 40,5%");
    const shares = glide?.overrides.added_milestones.map((m) => m.params.equity_share);
    expect(shares).toEqual(["0.800", "0.721", "0.642", "0.563", "0.484", "0.405"]);
    expect(glide?.overrides.added_milestones.at(-1)?.on_date).toBe("2040-01-01");

    // The glide projects: tick it in the picker and the engine accepts every rebalance.
    const projected = page.waitForResponse(
      (r) =>
        r.url().endsWith("/api/project") &&
        (r.request().postDataJSON() as { scenario_id?: number }).scenario_id === glide?.id,
    );
    await page.getByRole("checkbox", { name: "Glidepath 80% → 40,5%" }).check();
    expect((await projected).status()).toBe(200);

    const mine = scenarios.filter(
      (s) => s.name.startsWith("Glidepath") || s.name.startsWith("No glide"),
    );
    for (const s of mine) {
      expect((await request.delete(`/api/scenarios/${s.id}`)).status()).toBe(204);
    }
  } finally {
    await request.delete(`/api/accounts/${bond.id}`);
  }
});
