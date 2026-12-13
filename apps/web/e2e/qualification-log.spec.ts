import { expect, test } from "@playwright/test";

const log = new URL(
  "../../../docs/enterprise-architecture/08-implementation/PPC-LOG-001_Program_Build_and_Decision_Log.html",
  import.meta.url,
);

test("the offline log keeps the provisional limit and adapter status readable", async ({ page }) => {
  await page.goto(log.href);
  const epm = page.locator(".adapter-card").filter({ has: page.getByText("EPM", { exact: true }) });
  const status = page.locator(".kpi-val").first();
  await expect(epm.locator(".badge")).toHaveText("Blocked");
  await expect(status).toHaveText("QUALIFIED_PROVISIONAL");
  await expect(page.getByText(/The highest permitted R6 verdict is QUALIFIED_PROVISIONAL/)).toBeVisible();

  for (const width of [1440, 1024, 768, 390, 320]) {
    await page.setViewportSize({ width, height: 900 });
    await expect(status).toBeVisible();
    await expect(epm.locator(".badge")).toBeVisible();
    // Tables can scroll within their containers. Status cards must fit without scrolling.
    const clipped = await page.locator("html, .kpi, .top-pill, .adapter-card").evaluateAll((elements) =>
      elements.filter((e) => e.scrollWidth > e.clientWidth + 1).map((e) => e.className || e.tagName),
    );
    expect.soft(clipped, `Qualification log at ${width}px`).toEqual([]);
  }
});
