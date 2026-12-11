import { expect, type Page, test } from "@playwright/test";

/** "140.000" is how the app shows € 140.000, so a Dutch user types it that way. It once
 * saved as € 140. In English the same text could mean 140, so the drawer refuses it. */

const ACCOUNT = "Cash buffer";

type Account = { id: number; name: string; manual_value: string };

async function cashBufferAccount(page: Page): Promise<Account> {
  const accounts: Account[] = await (await page.request.get("/api/accounts")).json();
  const account = accounts.find((a) => a.name === ACCOUNT);
  if (!account) throw new Error(`no ${ACCOUNT} in the seeded household`);
  return account;
}

async function cashBuffer(page: Page): Promise<string> {
  return (await cashBufferAccount(page)).manual_value;
}

test.describe("nl", () => {
  test.use({ locale: "nl-NL" });

  test("saves 140.000 as € 140.000 and never as € 140", async ({ page }) => {
    // The specs share this server: the seed's value goes back even when an assertion fails.
    const seeded = await cashBufferAccount(page);
    try {
      await page.goto("/#today");
      await page.getByRole("button", { name: `Bewerken: ${ACCOUNT}` }).click();
      const drawer = page.getByRole("dialog");
      const value = drawer.getByLabel("Huidige waarde (EUR)");
      await expect(value).toHaveValue("10000,00");

      await value.fill("140.000");
      await drawer.getByRole("button", { name: "Opslaan", exact: true }).click();
      await expect(drawer).not.toBeVisible();
      expect(await cashBuffer(page)).toBe("140000.00");
      await expect(page.getByText(/€\s140,00/)).toHaveCount(0);

      // Typing it back the Dutch way checks the parse once more.
      await page.getByRole("button", { name: `Bewerken: ${ACCOUNT}` }).click();
      await value.fill("10.000");
      await drawer.getByRole("button", { name: "Opslaan", exact: true }).click();
      await expect(drawer).not.toBeVisible();
      expect(await cashBuffer(page)).toBe("10000.00");
    } finally {
      // Soft: a failed restore is reported without hiding why the test itself failed.
      const restored = await page.request.put(`/api/accounts/${seeded.id}`, { data: seeded });
      expect.soft(restored.ok()).toBeTruthy();
    }
  });
});

test("refuses 140.000 in English instead of guessing", async ({ page }) => {
  await page.goto("/#today");
  await page.getByRole("button", { name: `Edit: ${ACCOUNT}` }).click();
  const drawer = page.getByRole("dialog");
  await drawer.getByLabel("Current value (EUR)").fill("140.000");
  await drawer.getByRole("button", { name: "Save", exact: true }).click();
  await expect(drawer).toBeVisible();
  await expect(drawer.getByText("“140.000” can be read two ways", { exact: false })).toBeVisible();
  await expect(drawer.getByText("Fix the marked field to save.")).toBeVisible();
  await expect(drawer.getByLabel("Current value (EUR)")).toHaveAttribute("aria-invalid", "true");
  expect(await cashBuffer(page)).toBe("10000.00");
});
