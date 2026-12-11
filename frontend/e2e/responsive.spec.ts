import { expect, test } from "@playwright/test";

test.describe("Narrow touch layouts", () => {
  test.use({ hasTouch: true, reducedMotion: "reduce" });

  for (const width of [320, 375]) {
    test(`${width}px navigation and account editing fit the viewport`, async ({ page }) => {
      await page.setViewportSize({ width, height: 800 });
      await page.goto("/#today");
      const nav = page.getByRole("navigation", { name: "Views" });
      for (const name of ["Today", "Plan", "Flows", "Settings"]) {
        const destination = nav.getByRole("button", { name, exact: true });
        await destination.tap();
        await expect(destination).toHaveAttribute("aria-current", "page");
        if (name === "Settings") await expect(page.getByLabel("Theme")).toBeVisible();
        else {
          const figure =
            name === "Today" ? "dd.text-3xl" : name === "Plan" ? "dd.text-2xl" : ".tabular-nums";
          await expect(page.locator(figure).first()).toHaveText(/[1-9]/);
        }
        expect((await destination.boundingBox())?.height).toBeGreaterThanOrEqual(44);
        const dimensions = await page.evaluate(() => ({
          page: document.documentElement.scrollWidth,
          viewport: window.innerWidth,
          content: document.querySelector("main")?.scrollWidth,
          available: document.querySelector("main")?.clientWidth,
        }));
        expect(dimensions.viewport).toBe(width);
        expect(dimensions.page).toBeLessThanOrEqual(width);
        expect(dimensions.content).toBeLessThanOrEqual(dimensions.available ?? -1);
        if (name === "Plan") {
          // The deck's tab groups wrap rather than scroll: every tab is on screen.
          await expect(page.getByRole("tablist", { name: "Evidence" })).toBeVisible();
          const deckTabs = page
            .getByRole("tablist", { name: /^(Decisions|Evidence)$/ })
            .getByRole("tab");
          expect(await deckTabs.count()).toBeGreaterThanOrEqual(7);
          // boundingBox, not evaluateAll: a page-world read after a named getByRole crashes
          // Playwright's Firefox 159 (microsoft/playwright#43967).
          for (const tab of await deckTabs.all()) {
            const box = await tab.boundingBox();
            expect((box?.x ?? Infinity) + (box?.width ?? 0)).toBeLessThanOrEqual(width);
          }
          const scenarios = page.getByRole("tab", { name: "Scenarios", exact: true });
          await scenarios.scrollIntoViewIfNeeded();
          expect(
            await scenarios.evaluate((el) => el.getBoundingClientRect().right),
          ).toBeLessThanOrEqual(width);
          await scenarios.tap();
          await expect(scenarios).toHaveAttribute("aria-selected", "true");
        }
      }
      await nav.getByRole("button", { name: "Today", exact: true }).tap();
      await page
        .getByRole("button", { name: /^Edit:/ })
        .first()
        .tap();
      const drawer = page.getByRole("dialog");
      await expect(drawer).toBeVisible();
      expect((await drawer.boundingBox())?.width).toBeLessThanOrEqual(width);
      await drawer.getByRole("button", { name: "Cancel", exact: true }).tap();
      await expect(drawer).not.toBeVisible();
    });
  }
});

test("keyboard opens and closes an account drawer with focus restored", async ({ page }) => {
  await page.goto("/#today");
  const edit = page.getByRole("button", { name: /^Edit:/ }).first();
  await edit.focus();
  await page.keyboard.press("Enter");
  const drawer = page.getByRole("dialog");
  await expect(drawer).toBeVisible();
  await expect.poll(() => drawer.evaluate((el) => el.contains(document.activeElement))).toBe(true);
  for (let i = 0; i < 30; i++) {
    await page.keyboard.press("Tab");
    expect(await drawer.evaluate((el) => el.contains(document.activeElement))).toBe(true);
  }
  await page.keyboard.press("Escape");
  await expect(drawer).not.toBeVisible();
  await expect(edit).toBeFocused();
});

test("closing a drawer opened by a click never leaves focus on the page body", async ({ page }) => {
  // WebKit does not focus a clicked button, so the drawer has no opener to return to.
  await page.goto("/#today");
  await page
    .getByRole("button", { name: /^Edit:/ })
    .first()
    .click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).not.toBeVisible();
  await expect.poll(() => page.evaluate(() => document.activeElement !== document.body)).toBe(true);
});

test("deleting an account returns keyboard focus to the main content", async ({
  page,
  request,
}) => {
  const created = await request.post("/api/accounts", {
    data: {
      household_id: 1,
      name: "Focus check account",
      kind: "cash",
      tax_treatment: "nl.box3_bank",
      manual_value: "0.00",
    },
  });
  expect(created.ok()).toBe(true);
  const account = await created.json();
  try {
    await page.goto("/#today");
    const edit = page.getByRole("button", { name: "Edit: Focus check account", exact: true });
    await edit.focus();
    await page.keyboard.press("Enter");
    await page.getByRole("button", { name: "Delete…", exact: true }).click();
    await page.getByRole("button", { name: "Delete", exact: true }).click();
    await expect(edit).toHaveCount(0);
    await expect(page.locator("main")).toBeFocused();
  } finally {
    await request.delete(`/api/accounts/${account.id}`);
  }
});

test("a short viewport keeps the Dutch cash-flow editor usable", async ({ browser, baseURL }) => {
  const page = await browser.newPage({
    baseURL,
    locale: "nl-NL",
    viewport: { width: 320, height: 180 },
  });
  try {
    await page.goto("/#flows");
    await page.getByRole("button", { name: "+ kasstroom", exact: true }).click();
    const drawer = page.getByRole("dialog");
    const label = drawer.getByRole("textbox").first();
    await label.scrollIntoViewIfNeeded();
    await expect(label).toBeInViewport({ ratio: 1, timeout: 2_000 });
    const save = drawer.getByRole("button", { name: "Opslaan", exact: true });
    await save.scrollIntoViewIfNeeded();
    await expect(save).toBeInViewport({ ratio: 1 });

    await page.setViewportSize({ width: 320, height: 800 });
    await label.scrollIntoViewIfNeeded();
    await expect(save).toBeInViewport({ ratio: 1 });
  } finally {
    await page.close();
  }
});

test("a tall editor keeps Save pinned in view without scrolling", async ({ browser, baseURL }) => {
  const page = await browser.newPage({ baseURL, viewport: { width: 375, height: 400 } });
  try {
    await page.goto("/#today");
    await page.getByRole("button", { name: "+ account", exact: true }).click();
    const drawer = page.getByRole("dialog");
    // The form must overflow, or a short form would pass without a pinned footer.
    await expect(drawer.locator("input, select").last()).not.toBeInViewport();
    await expect(drawer.getByRole("button", { name: "Save", exact: true })).toBeInViewport({
      ratio: 1,
    });
  } finally {
    await page.close();
  }
});

test("a phone lists each cash flow as a card with its details and Edit", async ({
  browser,
  request,
  baseURL,
}) => {
  const [household] = await (await request.get("/api/households")).json();
  const created = await request.post("/api/cash-flows", {
    data: {
      household_id: household.id,
      label: "Card check flow",
      amount_monthly: "125.00",
      kind: "expense",
      start_date: "2030-01-01",
    },
  });
  expect(created.ok()).toBe(true);
  const flow = await created.json();
  const page = await browser.newPage({ baseURL, viewport: { width: 375, height: 800 } });
  try {
    await page.goto("/#flows");
    const card = page.getByRole("listitem").filter({ hasText: "Card check flow" });
    await expect(card.getByRole("term")).toHaveText(["Owner", "Period"]);
    const edit = card.getByRole("button", { name: "Edit: Card check flow", exact: true });
    await edit.scrollIntoViewIfNeeded();
    await edit.click();
    await expect(page.getByRole("dialog")).toBeVisible();
  } finally {
    await page.close();
    await request.delete(`/api/cash-flows/${flow.id}`);
  }
});

test.describe("Phone touch targets", () => {
  test.use({ hasTouch: true, viewport: { width: 390, height: 844 } });

  test("every rail slider is at least 44px tall", async ({ page }) => {
    await page.goto("/#plan");
    await page.getByText("Assumptions", { exact: true }).first().tap();
    const sliders = page.locator("input[type=range]");
    await expect(sliders.first()).toBeVisible();
    expect(await sliders.count()).toBeGreaterThanOrEqual(3);
    for (const slider of await sliders.all()) {
      if (!(await slider.isVisible())) continue;
      expect((await slider.boundingBox())?.height).toBeGreaterThanOrEqual(44);
    }
  });
});

test("the final age label fits the Dutch chart at 320px", async ({ browser, request, baseURL }) => {
  const [household] = await (await request.get("/api/households")).json();
  const page = await browser.newPage({
    baseURL,
    locale: "nl-NL",
    viewport: { width: 320, height: 800 },
  });
  try {
    expect(
      (
        await request.put(`/api/households/${household.id}`, {
          data: { ...household, life_expectancy_age: 100 },
        })
      ).ok(),
    ).toBe(true);
    await page.clock.setFixedTime(new Date("2026-11-28T12:00:00Z"));
    await page.goto("/#plan");
    const chart = page.getByRole("group", { name: /^Vermogen van/ });
    const label = chart.getByText("leeftijd 100", { exact: true });
    await expect(label).toBeVisible();
    await page.evaluate(() => document.fonts.ready);
    await expect
      .poll(
        async () => {
          const bounds = await label.evaluate((el) => {
            const svg = el.closest("svg")?.getBoundingClientRect();
            const text = el.getBoundingClientRect();
            return svg && text.left >= svg.left && text.right <= svg.right;
          });
          return bounds;
        },
        { timeout: 2_000 },
      )
      .toBe(true);
  } finally {
    await request.put(`/api/households/${household.id}`, { data: household });
    await page.close();
  }
});

// WCAG 2.5.8: a pointer target at least 24 by 24 CSS px, so every point 12px from the dot's
// centre must still select the marker. The wide chart box scales down most at 640px, the
// narrow one at 375px.
for (const width of [375, 640, 1280]) {
  test(`${width}px milestone markers and the terms summary are 24px targets`, async ({
    browser,
    request,
    baseURL,
  }) => {
    const [household] = await (await request.get("/api/households")).json();
    const created = await request.post("/api/milestones", {
      data: {
        household_id: household.id,
        label: "Target size check",
        on_date: "2030-01-01",
        params: { type: "lump_sum_in", amount: "1000" },
      },
    });
    expect(created.ok()).toBe(true);
    const page = await browser.newPage({ baseURL, viewport: { width, height: 900 } });
    try {
      await page.goto("/#plan");
      const marker = page.getByRole("button", { name: "Milestone: Target size check" });
      await expect(marker).toBeVisible();
      const missed = await marker.evaluate((g) => {
        const dot = g.querySelector("circle.fill-ink-navy")?.getBoundingClientRect();
        if (!dot) return ["no dot"];
        const cx = dot.left + dot.width / 2;
        const cy = dot.top + dot.height / 2;
        const id = g.getAttribute("data-milestone-id");
        return [
          [-12, 0],
          [12, 0],
          [0, 12],
          [-12, 12],
          [12, 12],
        ]
          .filter(
            ([dx, dy]) =>
              document
                .elementFromPoint(cx + dx, cy + dy)
                ?.closest("[data-milestone-id]")
                ?.getAttribute("data-milestone-id") !== id,
          )
          .map(([dx, dy]) => `${dx},${dy}`);
      });
      expect(missed).toEqual([]);
      const summary = page.getByText("What these terms mean", { exact: true });
      const box = await summary.boundingBox();
      expect(box?.height).toBeGreaterThanOrEqual(24);
      expect(box?.width).toBeGreaterThanOrEqual(24);
    } finally {
      await request.delete(`/api/milestones/${(await created.json()).id}`);
      await page.close();
    }
  });
}
