import { expect, test } from "@playwright/test";
import { serve } from "./world";

// A table of facts (src/components/ui.tsx Facts) shades each label. On a phone a label sits above its value, and its
// shading runs the whole width of the row on every page that has one.
const PAGES = ["/tasks/t-9", "/settings"];

for (const [width, name] of [[390, "a phone"], [1280, "a wide screen"]] as const) {
  test(`on ${name} each label of a table of facts takes its whole place`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    await serve(page);
    for (const path of PAGES) {
      await page.goto(path);
      const labels = page.locator(".mh-facts-label:visible");
      await expect(labels.first(), path).toBeVisible();
      const widths = await labels.evaluateAll((cells) => cells.map((cell) => ({ label: cell.textContent, cell: cell.getBoundingClientRect().width, row: cell.parentElement!.getBoundingClientRect().width })));
      for (const { label, cell, row } of widths) {
        if (width < 768) expect(Math.abs(row - cell), `${path}: ${label}`).toBeLessThanOrEqual(1);
        else expect(Math.abs(180 - cell), `${path}: ${label}`).toBeLessThanOrEqual(1);
      }
    }
  });
}
