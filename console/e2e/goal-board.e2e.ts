// Created by Muxxy in run t-c4a74a328421:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { expect, test, type Page } from "@playwright/test";
import { serve } from "./world";

// The Board draws its seven columns in one row on a laptop. jsdom lays nothing out, so only a real browser can say
// that no column wraps under another and the page does not scroll sideways.

const COLUMNS = ["queued", "running", "review", "done", "attention", "stopped", "canceled"] as const;
const SAYS: Record<(typeof COLUMNS)[number], string> = {
  queued: "Queued: waiting for its turn",
  running: "Running now",
  review: "In review: pull request #30",
  done: "Done",
  attention: "Needs you: Retry it",
  stopped: "Failed",
  canceled: "Canceled",
};

// One issue in each column, as the planner serves them (planner/board.py).
const issues = COLUMNS.map((column, n) => ({
  ref: `github:o/r#${n + 1}`, title: `A task in ${column} with a title long enough to wrap onto a second line`, repo: "o/r", state: column === "done" ? "closed" : "open",
  depends_on: [], refused_reason: null, task_id: null, task_status: null, task_status_reason: null, pr_url: null, pr_state: null, checks: null,
  size: null, missing: [], n, column, says: SAYS[column], says_shown: false, card: true, removable: false, held_by_system: null,
  opens: { kind: "waiting", why: SAYS[column], waits_for: [] },
}));

async function board(page: Page): Promise<void> {
  await serve(page, {
    take: (route, url) => {
      if (route.request().method() !== "GET" || url.pathname !== "/v1/goals/g-1/issues") return false;
      void route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ issues, states_checked_at: "2026-12-02T10:00:00Z", states_complete: true }) });
      return true;
    },
  });
  await page.goto("/goals/g-1?tab=work");
  await page.getByTestId("column-canceled").waitFor();
}

for (const width of [1280, 1440]) {
  test(`all seven columns share one row at ${width}px with the left pane open`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await board(page);
    const tops = await Promise.all(COLUMNS.map(async (key) => {
      const column = page.getByTestId(`column-${key}`);
      await expect(column.getByTestId("issue-card")).toHaveCount(1);
      return Math.round((await column.boundingBox())!.y);
    }));
    expect(new Set(tops).size).toBe(1);
    const grid = await page.getByTestId("board").evaluate((el) => ({ board: el.scrollWidth - el.clientWidth, page: document.documentElement.scrollWidth - document.documentElement.clientWidth }));
    expect(grid).toEqual({ board: 0, page: 0 });
  });
}
