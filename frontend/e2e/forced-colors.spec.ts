import { type ElementHandle, expect, type Locator, type Page, test } from "@playwright/test";

test.skip(({ browserName }) => browserName === "webkit", "WebKit has no forced-colors mode");

// One screenshot pixel, as PNG bytes: the page's CSP blocks decoding it in the page, and
// two 1x1 PNGs from the same encoder are equal exactly when their pixels are.
const pixel = (page: Page, x: number, y: number) =>
  page.screenshot({ clip: { x, y, width: 1, height: 1 } });

type Point = { x: number; y: number };

// The pixel at the mark's point with the mark drawn, and with it hidden: the page
// background. The point is measured again before each shot, and must not have moved.
async function drawnAndBackground(
  page: Page,
  mark: Locator,
  at: (element: ElementHandle) => Promise<Point>,
) {
  // A handle, not the locator: a hidden slider leaves the accessibility tree.
  const element = await mark.elementHandle();
  if (!element) throw new Error(`no element for ${mark}`);
  const before = await at(element);
  const drawn = await pixel(page, before.x, before.y);
  await element.evaluate((el) => {
    (el as HTMLElement).style.visibility = "hidden";
  });
  const after = await at(element);
  const background = await pixel(page, after.x, after.y);
  await element.evaluate((el) => {
    (el as HTMLElement).style.visibility = "";
  });
  expect(after).toEqual(before);
  return { drawn, background };
}

// From the DOM, not `boundingBox()`: the hidden element still has its box.
const centre = (element: ElementHandle) =>
  element.evaluate((el) => {
    const r = (el as Element).getBoundingClientRect();
    return { x: r.x + r.width / 2, y: r.y + r.height / 2 };
  });

// No chart sweep between the two shots.
test.use({ reducedMotion: "reduce" });

// Forced colours replace author backgrounds, and an `appearance: none` slider and a
// legend swatch draw with nothing else: each must still paint over the page.
test("slider thumbs and legend swatches stay visible in forced colors", async ({ page }) => {
  await page.emulateMedia({ forcedColors: "active" });
  await page.goto("/#plan");
  await expect(page.locator("dd.text-2xl").first()).toHaveText(/[1-9]/, { timeout: 20_000 });
  // The Monte Carlo preview lands after the first figures and lengthens the chart's
  // summary, which moves the legend down: measure only once the plan has settled.
  await expect(page.getByText("Monte Carlo simulation finished.")).toBeAttached({
    timeout: 30_000,
  });

  const slider = page.getByRole("slider", { name: "Inflation" });
  // The 24px thumb's centre travels from 12px in to 12px short of the right edge.
  const thumbCentre = (element: ElementHandle) =>
    element.evaluate((el) => {
      const input = el as HTMLInputElement;
      const r = input.getBoundingClientRect();
      const share =
        (Number(input.value) - Number(input.min)) / (Number(input.max) - Number(input.min));
      return { x: r.x + 12 + share * (r.width - 24), y: r.y + r.height / 2 };
    });
  const thumb = await drawnAndBackground(page, slider, thumbCentre);
  expect.soft(thumb.drawn.equals(thumb.background), "slider thumb").toBe(false);

  const swatch = page.getByTestId("chart-legend").first().locator("span[aria-hidden=true]").first();
  await swatch.scrollIntoViewIfNeeded();
  const key = await drawnAndBackground(page, swatch, centre);
  expect.soft(key.drawn.equals(key.background), "legend swatch").toBe(false);
});
