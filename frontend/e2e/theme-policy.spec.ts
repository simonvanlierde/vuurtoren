import { expect, test } from "@playwright/test";

test("the production policy allows the saved theme without inline scripts", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.addInitScript(() => localStorage.setItem("vuurtoren-theme", "dark"));
  await page.goto("/");
  await expect(page.locator("html")).toHaveClass(/dark/);
  await expect(page.locator('link[rel="canonical"]')).toHaveAttribute(
    "href",
    "https://simonvanlierde.com/vuurtoren/",
  );
  // The directives this suite depends on, not the whole policy string: scripts load only
  // from the site, and the only outside host the page may fetch from is the pinned Pyodide path.
  const policy = await page
    .locator('meta[http-equiv="Content-Security-Policy"]')
    .getAttribute("content");
  const directives = new Map(
    (policy ?? "").split(";").map((directive) => {
      const [name, ...sources] = directive.trim().split(/\s+/);
      return [name, sources];
    }),
  );
  const scriptSrc = directives.get("script-src") ?? [];
  expect(scriptSrc).toContain("'self'");
  expect(scriptSrc).not.toContain("'unsafe-inline'");
  expect(scriptSrc.filter((source) => /^https?:/.test(source))).toEqual([]);
  expect(directives.get("connect-src")).toEqual([
    "'self'",
    expect.stringMatching(/^https:\/\/cdn\.jsdelivr\.net\/pyodide\/v\d+\.\d+\.\d+\/full\/$/),
  ]);
  expect(await page.locator("script:not([src])").count()).toBe(0);
  await expect(page.getByRole("button", { name: "Plan", exact: true })).toBeVisible();
  expect(errors).toEqual([]);
});
