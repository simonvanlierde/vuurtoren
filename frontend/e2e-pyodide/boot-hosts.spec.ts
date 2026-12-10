import { expect, test } from "@playwright/test";

// The gate names exactly what the boot fetches: the compiled wheels of this Pyodide release
// from jsDelivr, each checked against the site lockfile's sha256. Everything else, the
// runtime and the engine's wheels included, is served by the site itself.
test("the boot fetches only from this site and cdn.jsdelivr.net", async ({ page, baseURL }) => {
  test.setTimeout(180_000);
  const hosts = new Set<string>();
  const cdnUrls: string[] = [];
  // BrowserContext includes package downloads made by the worker.
  page.context().on("request", (r) => {
    const url = new URL(r.url());
    if (url.protocol.startsWith("http")) hosts.add(url.host);
    if (url.host === "cdn.jsdelivr.net") cdnUrls.push(url.pathname);
  });
  await page.goto("/");
  await page.getByRole("button", { name: /start the demo/i }).click();
  await expect(page.getByText(/\d+ tax figures with source/i).first()).toBeVisible({
    timeout: 150_000,
  });
  const { version } = (await import("pyodide/package.json", { with: { type: "json" } })).default;
  expect(cdnUrls.length).toBeGreaterThan(0);
  for (const p of cdnUrls) expect(p).toMatch(new RegExp(`^/pyodide/v${version}/full/[^/]+\\.whl$`));
  expect([...hosts].sort()).toEqual([new URL(baseURL ?? "").host, "cdn.jsdelivr.net"].sort());
});

test("the site lockfile matches every staged wheel and its uv.lock version", async ({
  request,
}) => {
  const { createHash } = await import("node:crypto");
  const { readFileSync } = await import("node:fs");
  const pins = (await import("../src/pyodide/wheels.json", { with: { type: "json" } })).default;
  const uvLock = readFileSync(new URL("../../uv.lock", import.meta.url), "utf8");
  const manifest = await (await request.get("/pyodide/manifest.json")).json();
  const lockfile = await (await request.get("/pyodide/pyodide-lock.json")).json();
  for (const name of manifest.packages) {
    const pkg = lockfile.packages[name];
    const wheel = await request.get(`/pyodide/${pkg.file_name}`);
    expect(wheel.ok()).toBe(true);
    expect(
      createHash("sha256")
        .update(await wheel.body())
        .digest("hex"),
    ).toBe(pkg.sha256);
    if (pins.pypi.includes(name)) {
      const block = uvLock.split("\n[[package]]\n").find((b) => b.startsWith(`name = "${name}"\n`));
      expect(pkg.version).toBe(/^version = "([^"]+)"/m.exec(block ?? "")?.[1]);
    }
  }
});
