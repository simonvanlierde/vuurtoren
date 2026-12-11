import { expect, type Locator, type Page, test } from "@playwright/test";

test.skip(({ browserName }) => browserName === "webkit", "WebKit has no forced-colors mode");

// One screenshot pixel, as PNG bytes: the page's CSP blocks decoding it in the page, and
// two 1x1 PNGs from the same encoder are equal exactly when their pixels are.
const pixel = (page: Page, x: number, y: number) =>
  page.screenshot({ clip: { x, y, width: 1, height: 1 } });

// The pixel at (x, y) with the element drawn, and with it hidden: the page background.
async function drawnAndBackground(page: Page, mark: Locator, x: number, y: number) {
  const drawn = await pixel(page, x, y);
  // A handle, not the locator: a hidden slider leaves the accessibility tree.
  const element = await mark.elementHandle();
  await element?.evaluate((el) => {
    (el as HTMLElement).style.visibility = "hidden";
  });
  const background = await pixel(page, x, y);
  await element?.evaluate((el) => {
    (el as HTMLElement).style.visibility = "";
  });
  return { drawn, background };
}

// Forced colours replace author backgrounds, and an `appearance: none` slider and a
// legend swatch draw with nothing else: each must still paint over the page.
test("slider thumbs and legend swatches stay visible in forced colors", async ({ page }) => {
  await page.emulateMedia({ forcedColors: "active" });
  await page.goto("/#plan");
  await expect(page.locator("dd.text-2xl").first()).toHaveText(/[1-9]/, { timeout: 20_000 });

  const slider = page.getByRole("slider", { name: "Inflation" });
  const box = await slider.boundingBox();
  if (!box) throw new Error("no slider box");
  const { value, min, max } = await slider.evaluate((el) => {
    const input = el as HTMLInputElement;
    return { value: Number(input.value), min: Number(input.min), max: Number(input.max) };
  });
  // The 24px thumb's centre travels from 12px in to 12px short of the right edge.
  const thumbX = box.x + 12 + ((value - min) / (max - min)) * (box.width - 24);
  const thumb = await drawnAndBackground(page, slider, thumbX, box.y + box.height / 2);
  expect.soft(thumb.drawn.equals(thumb.background), "slider thumb").toBe(false);

  const swatch = page.getByTestId("chart-legend").first().locator("span[aria-hidden=true]").first();
  await swatch.scrollIntoViewIfNeeded();
  const sb = await swatch.boundingBox();
  if (!sb) throw new Error("no swatch box");
  const key = await drawnAndBackground(page, swatch, sb.x + sb.width / 2, sb.y + sb.height / 2);
  expect.soft(key.drawn.equals(key.background), "legend swatch").toBe(false);
});
