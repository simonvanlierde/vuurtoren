import { expect, test } from "@playwright/test";

// The worker makes every network request in the browser build, and a static host sends no
// CSP header, so the worker must inherit the page's meta policy. A fetch to a host the
// policy does not list has to fail with a connect-src violation inside the worker.
test("the worker refuses a fetch the page policy does not allow", async ({ page }) => {
  const violations: string[] = [];
  page.on("console", (m) => {
    if (/Content[- ]Security[- ]Policy/i.test(m.text())) violations.push(m.text());
  });
  const workerEvent = page.waitForEvent("worker");
  await page.goto("/");
  await page.getByRole("button", { name: /start the demo/i }).click();
  const worker = await workerEvent;
  await expect(page.getByText(/\d+ tax figures with source/i).first()).toBeVisible({
    timeout: 150_000,
  });
  // The boot itself must not trip the policy: every request it makes is allowed.
  expect(violations).toEqual([]);
  const probe = await worker.evaluate(
    () =>
      new Promise<{ fetched: boolean; directive: string }>((resolve) => {
        let directive = "";
        self.addEventListener("securitypolicyviolation", (e) => {
          directive = (e as SecurityPolicyViolationEvent).effectiveDirective;
        });
        // The event is queued after the fetch settles, so give it a moment to arrive.
        const done = (fetched: boolean) => setTimeout(() => resolve({ fetched, directive }), 500);
        fetch("https://example.com/csp-probe", { mode: "no-cors" }).then(
          () => done(true),
          () => done(false),
        );
      }),
  );
  expect(probe).toEqual({ fetched: false, directive: "connect-src" });
});
