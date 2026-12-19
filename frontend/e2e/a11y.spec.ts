import { fileURLToPath } from "node:url";
import { expect, type Page, test } from "@playwright/test";

import { expectNoViolations } from "./axe";

const ACTUAL_EXPORT = fileURLToPath(
  new URL("../../tests/fixtures/actual-lighthouse-keepers.zip", import.meta.url),
);

const SURE_EXPORT = fileURLToPath(
  new URL("../../tests/fixtures/sure-lighthouse-keepers.zip", import.meta.url),
);

const figure = (page: Page, selector: string) =>
  expect(page.locator(selector).first()).toHaveText(/[1-9]/, { timeout: 20_000 });
const selectedTab = (page: Page, name: string) =>
  expect(page.getByRole("tab", { name })).toHaveAttribute("aria-selected", "true");

// [name, hash, wait until rendered]: axe checks only what is on the page, so each
// surface is scanned once its seeded figures are there.
const surfaces: [string, string, (page: Page) => Promise<void>][] = [
  ["Today", "today", (page) => figure(page, "dd.text-3xl")],
  ["Plan", "plan", (page) => figure(page, "dd.text-2xl")],
  ["Plan, Uncertainty lens", "monte-carlo", (page) => selectedTab(page, "Uncertainty")],
  [
    "Plan, Scenarios lens",
    "scenarios",
    async (page) => {
      await selectedTab(page, "Scenarios");
      await figure(page, "td.tabular-nums");
    },
  ],
  ["Flows", "flows", (page) => figure(page, ".tabular-nums")],
  ["Settings", "settings", (page) => expect(page.getByLabel("Theme")).toBeVisible()],
];

// Every surface and the account drawer against the seeded example household, in both
// colour schemes since contrast differs between them. The theme follows the system.
for (const scheme of ["light", "dark"] as const) {
  test.describe(`Accessibility (axe) — ${scheme}`, () => {
    test.use({ colorScheme: scheme });

    async function open(page: Page, hash: string) {
      await page.goto(`/#${hash}`);
      // Proves the scheme took effect, so the dark pass really scans the dark palette.
      const html = page.locator("html");
      if (scheme === "dark") {
        await expect(html).toHaveClass(/\bdark\b/);
      } else {
        await expect(html).not.toHaveClass(/\bdark\b/);
      }
    }

    for (const [name, hash, ready] of surfaces) {
      test(`${name} has no WCAG A/AA violations`, async ({ page }) => {
        await open(page, hash);
        await ready(page);
        await expectNoViolations(page);
      });
    }

    // Deck tabs activate on Enter/Space, so focus the tab and press Enter (works for any
    // activation mode); the click-only path would miss manual activation.
    for (const tab of ["Tax figures", "Milestones"]) {
      test(`Plan, ${tab} deck tab has no WCAG A/AA violations`, async ({ page }) => {
        await open(page, "plan");
        await figure(page, "dd.text-2xl");
        const trigger = page.getByRole("tab", { name: tab });
        await trigger.focus();
        await page.keyboard.press("Enter");
        await selectedTab(page, tab);
        await expectNoViolations(page);
      });
    }

    test("the person drawer has no WCAG A/AA violations", async ({ page }) => {
      await open(page, "settings");
      await page.getByRole("button", { name: /^Edit/ }).first().click();
      await expect(page.getByRole("dialog")).toBeVisible();
      const dialog = page.getByRole("dialog");
      await expect(dialog.getByLabel("Name")).toBeVisible();
      // Only the Austrian pension age reads it, and the example household is Dutch.
      await expect(dialog.getByLabel("Sex")).toHaveCount(0);
      await expectNoViolations(page);
    });

    test("the Actual import preview and its error have no WCAG A/AA violations", async ({
      page,
    }) => {
      await open(page, "settings");
      const pick = page.getByLabel("Choose an Actual export…");
      await pick.setInputFiles(ACTUAL_EXPORT);
      await expect(
        page.getByRole("table", { name: "Accounts in the Actual export" }),
      ).toBeAttached();
      // Apply waits for a treatment, so it is aria-disabled, focusable and says why.
      const apply = page.getByRole("button", { name: "Import", exact: true });
      await expect(apply).toHaveAttribute("aria-disabled", "true");
      await expect(apply).toHaveAccessibleDescription(/tax treatment/i);
      await expectNoViolations(page);

      await pick.setInputFiles({
        name: "bad.zip",
        mimeType: "application/zip",
        buffer: Buffer.from("not a zip"),
      });
      await expect(
        page.getByRole("alert").filter({ hasText: "This file could not be read:" }),
      ).toBeVisible();
      await expectNoViolations(page);
    });

    test("the Sure import preview has no WCAG A/AA violations", async ({ page }) => {
      await open(page, "settings");
      await page.getByLabel("Choose a Sure export…").setInputFiles(SURE_EXPORT);
      await expect(page.getByRole("table", { name: "Accounts in the Sure export" })).toBeAttached();
      const action = (name: string) =>
        page.getByRole("combobox", { name: `Import as: ${name}`, exact: true });
      // A vehicle fits no kind, so it is skipped; a credit card comes in as a debt.
      await expect(action("Rowing Boat")).toHaveValue("skip");
      await expect(page.getByRole("combobox", { name: "Kind: Gull Card" })).toHaveValue("debt");
      await expectNoViolations(page);
    });

    test("the glidepath template with an unreadable share has no WCAG A/AA violations", async ({
      page,
      request,
    }) => {
      // The seeded household has no bond account, and the glidepath form needs both sides.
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
        await open(page, "scenarios");
        await page.getByRole("tab", { name: "Templates" }).click();
        const section = page.getByRole("region", { name: "Glidepath" });
        await section.getByLabel("Equity at end %").fill("abc");
        await expect(section.getByLabel("Equity at end %")).toHaveAttribute("aria-invalid", "true");
        await expectNoViolations(page);
      } finally {
        expect.soft((await request.delete(`/api/accounts/${bond.id}`)).ok()).toBeTruthy();
      }
    });

    test("the milestone drawer on Rebalance has no WCAG A/AA violations", async ({ page }) => {
      await open(page, "plan");
      await page.getByRole("tab", { name: "Milestones" }).click();
      await page.getByRole("button", { name: "+ milestone" }).click();
      const drawer = page.getByRole("dialog");
      await drawer.getByRole("button", { name: "Rebalance" }).click();
      await expect(drawer.getByLabel("Equity share (fraction)")).toBeVisible();
      await expectNoViolations(page);
    });

    test("the account drawer has no WCAG A/AA violations", async ({ page }) => {
      await open(page, "today");
      await page.getByRole("button", { name: "Edit" }).first().click();
      await expect(page.getByRole("dialog")).toBeVisible();
      await expectNoViolations(page);
    });
  });
}

// One Dutch pass: translated labels change lengths and the page language, which axe
// checks (html-has-lang, valid-lang).
test.describe("Accessibility (axe) — Dutch", () => {
  test.use({ locale: "nl-NL" });

  test("Plan has no WCAG A/AA violations and lang follows the locale", async ({ page }) => {
    await page.goto("/#plan");
    await expect(page.locator("html")).toHaveAttribute("lang", "nl");
    await figure(page, "dd.text-2xl");
    await expectNoViolations(page);
  });
});

test("the inflation slider shows keyboard focus in forced colors", async ({ page }) => {
  await page.emulateMedia({ forcedColors: "active" });
  await page.goto("/#plan");
  const slider = page.getByRole("slider", { name: "Inflation" });
  await slider.focus();
  await slider.press("ArrowRight");
  await expect(slider).toBeFocused();
  await expect(slider).toHaveCSS("outline-style", "solid");
  await expect(slider).toHaveCSS("outline-width", "2px");
});

test("an unreadable percentage is flagged and keeps the slider where it was", async ({ page }) => {
  await page.goto("/#plan");
  const slider = page.getByRole("slider", { name: "Inflation" });
  const before = await slider.inputValue();
  const box = page.getByRole("textbox", { name: "Inflation" });
  const error = page.getByRole("alert").filter({ hasText: "Not a number" });
  // Half-typed text is invalid but not yet announced: the alert waits for blur.
  await box.fill("-");
  await expect(box).toHaveAttribute("aria-invalid", "true");
  await expect(error).toHaveCount(0);
  await box.fill("abc");
  await box.blur();
  await expect(error).toBeVisible();
  await expect(box).toHaveValue("abc");
  await expect(box).toHaveAttribute("aria-describedby", (await error.getAttribute("id")) ?? "");
  await expect(slider).toHaveValue(before);
  await box.fill("2,5");
  await expect(error).toHaveCount(0);
  await expect(slider).toHaveValue("0.025");
});
