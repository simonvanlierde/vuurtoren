import { fileURLToPath } from "node:url";
import { expect, type Page, test } from "@playwright/test";
import { expectNoViolations } from "../e2e/axe";

const ACTUAL = fileURLToPath(
  new URL("../../tests/fixtures/actual-lighthouse-keepers.zip", import.meta.url),
);

// The start screen is the front door for a visitor's own numbers, not only the example:
// it says that nothing outlives the tab but an export, and offers three ways in.
async function gate(page: Page) {
  // Every text the gate's live region shows, so a raw message key cannot slip past.
  await page.addInitScript(() => {
    const seen: string[] = [];
    (window as unknown as { statusTexts: string[] }).statusTexts = seen;
    new MutationObserver(() => {
      const text = document.querySelector('[role="status"]')?.textContent?.trim();
      if (text && seen.at(-1) !== text) seen.push(text);
    }).observe(document, { subtree: true, childList: true, characterData: true });
  });
  await page.goto("/");
  await expect(page.getByText(/close or reload the tab, so export it to a file/)).toBeVisible();
  await expect(page.getByRole("button", { name: "Try the example" })).toBeVisible();
  await expectNoViolations(page);
}

test("start with my own numbers opens an empty household", async ({ page }) => {
  test.setTimeout(400_000);
  await gate(page);
  await page.getByRole("button", { name: "Start with my own numbers" }).click();
  await expect(page.getByRole("heading", { name: "Getting started" })).toBeVisible({
    timeout: 150_000,
  });
  expect(new URL(page.url()).hash).toBe("#today");
  await expect(page.getByRole("button", { name: "Create household" })).toBeVisible();
  // Not the example household, and nothing yet to lose on a reload.
  await expect(page.getByText("Example household, not yours.")).toHaveCount(0);
  await expect(page.getByText(/Unsaved changes: export them/)).toHaveCount(0);
  await expectNoRawKeys(page);
});

async function expectNoRawKeys(page: Page) {
  const texts = await page.evaluate(
    () => (window as unknown as { statusTexts: string[] }).statusTexts,
  );
  expect(texts).toContain("Preparing an empty household…");
  expect(texts.filter((t) => /demo\.gate\./.test(t))).toEqual([]);
}

test("import from a budget app starts empty and lands on the import", async ({ page }) => {
  test.setTimeout(400_000);
  await gate(page);
  await page.getByRole("button", { name: "Import from a budget app" }).click();
  // An import needs a household to land in, so the name field comes first and has focus.
  const name = page.getByLabel("Name", { exact: true });
  await expect(name).toBeFocused({ timeout: 150_000 });
  expect(new URL(page.url()).hash).toBe("#settings/import");
  // The reason a household comes first is read with the field it explains.
  await expect(name).toHaveAccessibleDescription(
    /An import fills a household, so create one first/,
  );
  await expectNoRawKeys(page);
  await name.fill("Vuurtorenwachters");
  await page.getByRole("button", { name: "Create", exact: true }).click();

  await expect(page.getByRole("heading", { name: "Import from Actual Budget" })).toBeFocused({
    timeout: 20_000,
  });
  await page.getByLabel("Choose an Actual export…").setInputFiles(ACTUAL);
  const treatment = (account: string) =>
    page.getByRole("combobox", { name: `Tax treatment: ${account}` });
  await treatment("Harbour Current").selectOption("nl.box3_bank");
  await treatment("Gull Savings").selectOption("nl.box3_bank");
  await treatment("Tidewater Index Fund").selectOption("nl.box3_investment");
  await page.getByRole("button", { name: "Import", exact: true }).click();
  await expect(page.getByText(/^Imported: /)).toBeVisible({ timeout: 30_000 });
  await expect(page.getByText(/Unsaved changes: export them/)).toBeVisible();
});
