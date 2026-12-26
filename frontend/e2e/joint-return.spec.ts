import { expect, test } from "@playwright/test";

type Row = { id: number; name: string } & Record<string, unknown>;

// Marks one person of the seeded couple as a US person, and puts everything back: the
// other specs share this database.
test("a US household compares a joint return with its own filing", async ({ page, request }) => {
  const list = async (path: string) => (await (await request.get(path)).json()) as Row[];
  const [sam, alex, ...rest] = await list("/api/people");
  expect(rest).toEqual([]);
  const accounts = await list("/api/accounts");
  const funds = accounts.filter(
    (a) => a.owner_person_id === alex.id && (a.kind === "equity" || a.kind === "bond"),
  );
  const added = (await (
    await request.post("/api/accounts", {
      data: {
        household_id: alex.household_id,
        name: "Spouse fund",
        kind: "equity",
        tax_treatment: "nl.box3_investment",
        manual_value: "20000",
        owner_person_id: alex.id,
      },
    })
  ).json()) as Row;

  try {
    await page.goto("/#scenarios");
    await page.getByRole("tab", { name: "Templates" }).click();
    await expect(page.getByRole("region", { name: "Allocation" })).toBeVisible();
    const section = page.getByRole("region", { name: "US joint return" });
    await expect(section).toHaveCount(0);

    await request.put(`/api/people/${sam.id}`, {
      data: { ...sam, us_person: true, us_filing_status: "married_filing_separately" },
    });
    await page.reload();
    await page.getByRole("tab", { name: "Templates" }).click();
    await expect(section).toContainText("Spouse fund");
    // The model limits name the US beside the country of residence.
    await expect(page.getByText(/NL \+ US/)).toBeVisible();

    for (const a of [...funds, added])
      await request.put(`/api/accounts/${a.id}`, {
        data: { ...a, overlay_treatment: "us.pfic_mtm" },
      });
    await page.reload();
    await page.getByRole("tab", { name: "Templates" }).click();
    await expect(section).toContainText("It is not advice");
    await section.getByRole("button", { name: "Add joint-return scenario" }).click();

    const projected = page.waitForResponse(
      (r) => r.url().endsWith("/api/project") && r.request().postDataJSON()?.scenario_id != null,
    );
    await page.getByRole("checkbox", { name: "US joint return" }).check();
    expect((await projected).status()).toBe(200);
  } finally {
    for (const s of await list("/api/scenarios"))
      if (s.name === "US joint return") await request.delete(`/api/scenarios/${s.id}`);
    await request.delete(`/api/accounts/${added.id}`);
    for (const a of funds) await request.put(`/api/accounts/${a.id}`, { data: a });
    await request.put(`/api/people/${sam.id}`, { data: sam });
  }
});
