import { expect, test } from "@playwright/test";

test.skip(({ browserName }) => browserName === "webkit", "WebKit has no forced-colors mode");

// Forced colours replace author backgrounds, and an `appearance: none` slider and a
// legend swatch draw with nothing else: each must still paint something over the page.
test("sliders and legend swatches stay visible in forced colors", async ({ page }) => {
  await page.emulateMedia({ forcedColors: "active" });
  await page.goto("/#plan");
  await expect(page.locator("dd.text-2xl").first()).toHaveText(/[1-9]/, { timeout: 20_000 });
  const marks = [
    page.getByRole("slider", { name: "Inflation" }),
    page.locator("li > span[aria-hidden=true]").first(),
  ];
  for (const mark of marks) {
    await mark.scrollIntoViewIfNeeded();
    const clip = await mark.boundingBox();
    expect(clip).not.toBeNull();
    const drawn = await page.screenshot({ clip: clip ?? undefined });
    // A handle, not the locator: a hidden slider leaves the accessibility tree.
    const element = await mark.elementHandle();
    await element?.evaluate((el) => {
      (el as HTMLElement).style.visibility = "hidden";
    });
    const background = await page.screenshot({ clip: clip ?? undefined });
    await element?.evaluate((el) => {
      (el as HTMLElement).style.visibility = "";
    });
    expect.soft(drawn.equals(background), `${mark}`).toBe(false);
  }
});
