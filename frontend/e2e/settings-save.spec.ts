import { expect, type Page, test } from "@playwright/test";

// Settings has more than one live region (the Actual import has its own), so scope to the household form.
const householdStatus = (page: Page) =>
  page.locator("form", { has: page.getByLabel("Plan until age") }).getByRole("status");

// Restore the shared example household after each check.
test("household save feedback survives the saved household refetch", async ({ page, request }) => {
  const [household] = await (await request.get("/api/households")).json();
  try {
    await page.goto("/#settings");
    await page.getByLabel("Name", { exact: true }).fill("Saved household");
    await page.getByRole("button", { name: "Save", exact: true }).click();
    await expect(page.getByText("Saved ✓", { exact: true })).toBeVisible();
    await expect(page.getByLabel("Name", { exact: true })).toHaveValue("Saved household");
  } finally {
    await request.put(`/api/households/${household.id}`, { data: household });
  }
});

test("household status stays quiet until a save, and a blank age cannot be saved", async ({
  page,
}) => {
  await page.goto("/#settings");
  await expect(householdStatus(page)).toHaveText("");
  await page.getByLabel("Plan until age", { exact: true }).fill("");
  await expect(
    page.getByText("Plan until age needs a whole number", { exact: true }),
  ).toBeVisible();
  await expect(page.getByRole("button", { name: "Save", exact: true })).toBeDisabled();
});

test("editing during a household save keeps the newer unsaved draft", async ({ page, request }) => {
  const [household] = await (await request.get("/api/households")).json();
  let release = () => {};
  const held = new Promise<void>((resolve) => {
    release = resolve;
  });
  let received = () => {};
  const requested = new Promise<void>((resolve) => {
    received = resolve;
  });
  await page.route("**/api/households/*", async (route) => {
    if (route.request().method() !== "PUT") return route.continue();
    const response = await route.fetch();
    received();
    await held;
    await route.fulfill({ response });
  });
  try {
    await page.goto("/#settings");
    const name = page.getByLabel("Name", { exact: true });
    const save = page.getByRole("button", { name: "Save", exact: true });
    await name.fill("Submitted household");
    await save.click();
    await requested;
    await expect(householdStatus(page)).toHaveText("Saving…");
    await name.fill("Newer unsaved household");
    release();
    await expect(save).toBeEnabled();
    await expect(name).toHaveValue("Newer unsaved household");
    await expect(page.getByText("Unsaved changes", { exact: true })).toBeVisible();
    await expect(page.getByText("Saved ✓", { exact: true })).not.toBeVisible();
    expect((await (await request.get("/api/households")).json())[0].name).toBe(
      "Submitted household",
    );
    await save.click();
    await expect(householdStatus(page)).toHaveText("Saved ✓");
    expect((await (await request.get("/api/households")).json())[0].name).toBe(
      "Newer unsaved household",
    );
  } finally {
    release();
    await request.put(`/api/households/${household.id}`, { data: household });
  }
});

test("display preferences save immediately across reloads", async ({ page }) => {
  await page.goto("/#settings");
  await expect(
    page.getByText("Language, theme and display currency save immediately on this device."),
  ).toBeVisible();
  await page.getByLabel("Theme", { exact: true }).selectOption("dark");
  await page.getByLabel("Display currency", { exact: true }).selectOption("quote");
  await page.getByLabel("Language", { exact: true }).selectOption("nl");
  await page.reload();
  await expect(page.getByLabel("Taal", { exact: true })).toHaveValue("nl");
  await expect(page.getByLabel("Thema", { exact: true })).toHaveValue("dark");
  await expect(page.locator("#settings-currency")).toHaveValue("quote");
});

test("tax editor explains the selected year and keeps edits in that year", async ({ page }) => {
  await page.goto("/#plan");
  await page.getByRole("tab", { name: "Tax figures", exact: true }).click();
  await page.getByLabel("Year", { exact: true }).fill("2030");
  await expect(page.getByText("Edits apply only to 2030.", { exact: false })).toBeVisible();
  await page.getByRole("button", { name: "Override Rate,", exact: false }).first().click();
  await page.getByRole("textbox", { name: "Rate", exact: true }).fill("40");
  await page.getByLabel("Year", { exact: true }).fill("2031");
  await expect(page.getByText("Edits apply only to 2031.", { exact: false })).toBeVisible();
  await expect(page.getByRole("textbox", { name: "Rate", exact: true })).not.toBeVisible();
  await page.getByLabel("Year", { exact: true }).fill("2030");
  await expect(page.getByRole("textbox", { name: "Rate", exact: true })).toHaveValue("40");
  const editedRate = page.getByRole("row").filter({
    has: page.getByRole("textbox", { name: "Rate", exact: true }),
  });
  // An edit keeps the figure's source year; it does not relabel it with the edited year.
  await expect(editedRate.getByText("source year 2030", { exact: true })).not.toBeVisible();
});

test("tax money labels keep the source year through an edit", async ({ page }) => {
  await page.goto("/#plan");
  await page.getByRole("tab", { name: "Tax figures", exact: true }).click();
  await page.getByLabel("Year", { exact: true }).fill("2027");
  const allowance = page.getByRole("row").filter({
    has: page.getByText("WWR heffingsvrij resultaat (per person)", { exact: true }),
  });
  const forfaitAllowance = page.getByRole("row").filter({
    has: page.getByText("Heffingsvrij vermogen (per person)", { exact: true }),
  });
  await expect(allowance.getByText("amount in 2026 prices", { exact: true })).toBeVisible();
  await expect(forfaitAllowance.getByText("amount in 2027 prices", { exact: true })).toBeVisible();
  await allowance.getByRole("button", { name: /^Override / }).click();
  await allowance.getByRole("textbox").fill("1900");
  // The edited amount is in the same 2026 prices as the figure it replaces.
  await expect(allowance.getByText("amount in 2026 prices", { exact: true })).toBeVisible();
  await expect(allowance.getByText("amount in 2027 prices", { exact: true })).not.toBeVisible();
  await allowance.getByRole("button", { name: /^Reset / }).click();
  await expect(allowance.getByText("amount in 2026 prices", { exact: true })).toBeVisible();
});

test("Dutch tax overrides accept a decimal comma without rounding", async ({
  browser,
  baseURL,
}) => {
  const page = await browser.newPage({
    baseURL,
    locale: "nl-NL",
    viewport: { width: 320, height: 800 },
  });
  try {
    await page.goto("/#plan");
    await page.getByRole("tab", { name: "Belastingcijfers", exact: true }).click();
    const box3 = page.getByRole("region", { name: "Belastingpaneel" }).locator("details").first();
    await box3.locator("summary").click();
    await box3
      .getByRole("button", { name: /^Aanpassen / })
      .first()
      .click();
    const input = box3.getByRole("textbox").first();
    await input.fill("41,0123");
    await expect(input).toHaveAttribute("aria-invalid", "false", { timeout: 2_000 });
    await expect(input).toHaveValue("41,0123");

    const projection = page.waitForRequest((req) => {
      const years = req.url().endsWith("/api/project") && req.postDataJSON()?.overrides?.tax?.NL;
      return (
        years &&
        Object.values(years).some(
          (fields) => (fields as { box3_rate?: string }).box3_rate === "0.420123",
        )
      );
    });
    await input.fill("42,0123");
    await projection;
  } finally {
    await page.close();
  }
});
