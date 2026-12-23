import { expect, test, type Page } from "@playwright/test";
import { serve } from "./world";

// A chart's numbers as a table (src/components/ChartTable.tsx) as a browser draws it, on the User activity tab: jsdom
// lays nothing out, so only this can say that the headings leave the view as the rows scroll, or that the table runs
// past the page.

const DAYS = Array.from({ length: 30 }, (_, i) => new Date(Date.UTC(2026, 10, 24 + i)).toISOString().slice(0, 10));
const FIGURES = [
  ["merged", "Pull requests merged", "count"], ["goals_started", "Goals started", "count"], ["documents_reviewed", "Documents reviewed", "count"],
  ["goals_met", "Goals met", "count"], ["tasks_run", "Tasks run", "count"], ["spend", "Spend", "usd"], ["active_users", "Active users", "users"],
];
// Each user's figures, a number for each day from the day's place.
const user = (name: string, of: Record<string, (i: number) => number>) => ({
  user: name, by_type: { goals_started: {} }, values: Object.fromEntries(FIGURES.map(([key]) => [key, DAYS.map((_, i) => of[key]?.(i) ?? 0)])),
});
const ACTIVITY = {
  bucket: "day", from: DAYS[0], to: DAYS[DAYS.length - 1], buckets: DAYS, goal_types: [],
  figures: FIGURES.map(([key, label, unit]) => ({ key, label, unit, by_type: false })),
  users: [
    user("ana.long-name@example.com", { merged: (i) => (i * 7) % 29, tasks_run: (i) => i + 1, spend: (i) => i * 1.37, active_users: () => 1 }),
    // Work, and none of it merged.
    user("bo.long-name@example.com", { tasks_run: (i) => (i > 27 ? 6 : 0), spend: (i) => (i > 27 ? 24.89 : 0), active_users: (i) => (i > 27 ? 1 : 0) }),
    user("system", { merged: (i) => (i % 6 ? 0 : 2), spend: (i) => (i % 6 ? 0 : 1.1) }),
  ],
};

async function open(page: Page) {
  await serve(page, {
    take: (route, url) => {
      if (url.pathname !== "/v1/sysadmin/users/activity") return false;
      void route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(ACTIVITY) });
      return true;
    },
  });
  await page.goto("/sysadmin/users?tab=activity");
  await page.getByText("By user", { exact: true }).click();
  await page.getByRole("button", { name: "Show as a table" }).click();
  return page.getByTestId("chart-table");
}

test("the headings stay in view as the rows scroll, each date is on one line, and the table keeps within the page", async ({ page }) => {
  const table = await open(page);
  const rows = table.getByRole("row");
  const day = async (row: number) => (await rows.nth(row).getByRole("cell").first().boundingBox())!.height;
  // A row of words that wrap is taller: the last row has the longest name and the first day.
  expect(await day(1)).toBeLessThan(60);
  await rows.last().scrollIntoViewIfNeeded();
  await expect(rows.last()).toBeInViewport();
  await expect(table.getByRole("columnheader", { name: "Tasks run" })).toBeInViewport();
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
});

test("on a phone each row is a card that shows every figure", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 800 });
  const card = (await open(page)).getByTestId("rows-cards").locator("[data-testid^=card-]").first();
  await card.scrollIntoViewIfNeeded();
  expect(await card.evaluate((e) => e.scrollHeight - e.clientHeight)).toBeLessThanOrEqual(1);
  await expect(card.getByText("Spend")).toBeInViewport();
});
