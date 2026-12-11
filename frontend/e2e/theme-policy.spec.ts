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
  // Pins the directives that guard scripts, fetches and injection, not the whole policy string:
  // scripts load only from the site, the Pyodide worker starts from a blob: bootstrap, and the
  // only outside host the page may fetch is the Pyodide path.
  const policy = await page
    .locator('meta[http-equiv="Content-Security-Policy"]')
    .getAttribute("content");
  const directives = new Map(
    (policy ?? "").split(";").map((directive) => {
      const [name, ...sources] = directive.trim().split(/\s+/);
      return [name, sources];
    }),
  );
  expect(directives.get("default-src")).toEqual(["'self'"]);
  expect(directives.get("script-src")).toEqual(["'self'", "'wasm-unsafe-eval'"]);
  expect(directives.get("connect-src")).toEqual([
    "'self'",
    expect.stringMatching(/^https:\/\/cdn\.jsdelivr\.net\/pyodide\/v\d+\.\d+\.\d+\/full\/$/),
  ]);
  expect(directives.get("worker-src")).toEqual(["'self'", "blob:"]);
  expect(directives.get("font-src")).toEqual(["'self'"]);
  expect(directives.get("img-src")).toEqual(["'self'"]);
  expect(directives.get("object-src")).toEqual(["'none'"]);
  expect(directives.get("base-uri")).toEqual(["'none'"]);
  expect(directives.get("form-action")).toEqual(["'none'"]);
  expect(await page.locator("script:not([src])").count()).toBe(0);
  await expect(page.getByRole("button", { name: "Plan", exact: true })).toBeVisible();
  expect(errors).toEqual([]);
});
