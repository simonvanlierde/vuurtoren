import { expect, type Page, test } from "@playwright/test";

// The browser build keeps everything in memory, so a reload loses every edit since the
// last export. The page asks before it lets that happen, and only then.
async function boot(page: Page) {
  await page.getByRole("button", { name: /start the demo/i }).click();
  await expect(page.getByLabel("Name", { exact: true })).not.toHaveValue("", { timeout: 150_000 });
}

/** Reloads and reports whether a beforeunload dialog asked first. A dismissed dialog
 * keeps the page, so the reload is left to time out. */
async function reloadAsks(page: Page): Promise<boolean> {
  let asked = false;
  page.once("dialog", (d) => {
    asked = d.type() === "beforeunload";
    void d.dismiss();
  });
  await page.reload({ timeout: 5_000 }).catch(() => {});
  page.removeAllListeners("dialog");
  return asked;
}

test("a reload asks first only while edits are unexported", async ({ page }) => {
  test.setTimeout(400_000);
  await page.goto("/#settings");
  await boot(page);
  // The demo seeded at boot is nothing to lose.
  expect(await reloadAsks(page)).toBe(false);

  await boot(page);
  // Not "Unsaved changes" alone: the household form says that about an unsaved draft.
  const banner = page.getByText(/Unsaved changes: export them/);
  await expect(banner).toHaveCount(0);
  const name = page.getByLabel("Name", { exact: true });
  await name.fill("Renamed household");
  await name.press("Enter");
  await expect(banner).toBeVisible({ timeout: 20_000 });
  await expect(page.getByRole("button", { name: "Dismiss" })).toHaveCount(0);
  expect(await reloadAsks(page)).toBe(true);
  // Dismissing the dialog kept the page and its edit.
  await expect(name).toHaveValue("Renamed household");

  const download = page.waitForEvent("download");
  await page.getByRole("button", { name: "Export JSON" }).click();
  await download;
  await expect(banner).toHaveCount(0);
  expect(await reloadAsks(page)).toBe(false);
});
