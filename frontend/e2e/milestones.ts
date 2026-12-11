import { expect, type Locator, type Page } from "@playwright/test";

/** Saves the milestone drawer and returns the new milestone's id, so the spec can delete
 * exactly what it made in its `finally`: every spec shares one seeded database. */
export async function saveNewMilestone(page: Page, drawer: Locator): Promise<number> {
  const created = page.waitForResponse(
    (r) => r.url().endsWith("/api/milestones") && r.request().method() === "POST",
  );
  await drawer.getByRole("button", { name: "Save", exact: true }).click();
  const response = await created;
  expect(response.status()).toBe(201);
  return (await response.json()).id;
}
