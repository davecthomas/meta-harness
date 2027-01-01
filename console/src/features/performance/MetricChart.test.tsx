import { fireEvent, render, screen, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import { KeyNumbers } from "./KeyNumbers";

afterEach(() => vi.unstubAllGlobals());

const BOTH = (average: number, median: number, count: number) => ({ average, median, count });
const NUMBERS = {
  since: "", until: "", tasks: 3, merged: 2,
  cost_per_task: BOTH(4, 4, 3), cost_per_pull_request: BOTH(5, 5, 2), cost_per_goal: BOTH(12, 12, 1),
  dollar_hours_per_completed_task: BOTH(2, 1.5, 2), tries_to_green: BOTH(1.5, 1.5, 2),
  first_try_green: { rate: 0.5, count: 1, of: 2 }, total_usd: "12.00", wasted_usd: "0.00", review_loop_usd: "0.00", hours: 3,
};
const SERIES = {
  bucket: "day",
  buckets: ["2026-11-21", "2026-11-22", "2026-11-23", "2026-11-24"],
  metrics: {
    cost_per_task: { average: [2, null, 5, null], median: [2, null, 5, null], count: [1, 0, 2, 0], overall: BOTH(4, 4, 3), trend: { slope: 1.5, intercept: 2 } },
    first_try_green: { rate: [null, null, 0.5, null], count: [0, 0, 2, 0], overall: { rate: 0.5, count: 1, of: 2 }, trend: null },
  },
};

function show() {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    const body = url.startsWith("/v1/performance/series") ? SERIES : NUMBERS;
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  render(<MantineProvider theme={theme}><MemoryRouter><KeyNumbers from="2026-11-21" to="2026-11-24" /></MemoryRouter></MantineProvider>);
  return asked;
}

test("pressing a big figure shows it over the days in view, with its median, the range's average and median, and the trend", async () => {
  const asked = show();
  fireEvent.click(await screen.findByRole("button", { name: "Cost per task: show it over time" }));

  const dialog = await screen.findByTestId("metric-dialog");
  expect(asked).toContain("/v1/performance/series?from=2026-11-21&to=2026-11-24&bucket=day");
  const chart = await within(dialog).findByTestId("metric-chart");
  expect(chart.querySelector('path[data-series="value"]')).toBeTruthy();
  expect(chart.querySelector('path[data-series="median"]')).toBeTruthy();
  expect(chart.querySelector('[data-guide="average"]')).toBeTruthy();
  expect(chart.querySelector('[data-guide="median"]')).toBeTruthy();
  expect(chart.querySelector('[data-guide="trend"]')).toBeTruthy();
  // A day with no task is a gap: the value line is two separate points, not a line through zero.
  expect(chart.querySelector('path[data-series="value"]')!.getAttribute("d")!.match(/M/g)).toHaveLength(2);
  expect(within(dialog).getByTestId("metric-legend").textContent).toBe("Each dayMedian each dayAverage over the rangeMedian over the rangeTrend");
});

test("a share is charted as a share, with no median, and a figure opens from the keyboard too", async () => {
  show();
  const card = await screen.findByRole("button", { name: "Merged on the first try: show it over time" });
  // A real button, which Enter and Space press.
  expect(card.tagName).toBe("BUTTON");
  fireEvent.click(card);
  const dialog = await screen.findByTestId("metric-dialog");
  const chart = await within(dialog).findByTestId("metric-chart");
  expect(chart.querySelector('path[data-series="median"]')).toBeNull();
  expect(chart.textContent).toContain("%");
});

test("a range over five weeks is charted a week at a time", async () => {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    const body = url.startsWith("/v1/performance/series") ? { ...SERIES, bucket: "week" } : NUMBERS;
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  render(<MantineProvider theme={theme}><MemoryRouter><KeyNumbers from="2026-09-01" to="2026-11-29" /></MemoryRouter></MantineProvider>);
  fireEvent.click(await screen.findByRole("button", { name: "Cost per task: show it over time" }));
  await screen.findByTestId("metric-dialog");
  expect(asked.some((url) => url.endsWith("bucket=week"))).toBe(true);
});

test("the chart names its metric and latest value, and offers its numbers as a table", async () => {
  show();
  fireEvent.click(await screen.findByRole("button", { name: "Cost per task: show it over time" }));
  const dialog = await screen.findByTestId("metric-dialog");
  const chart = await within(dialog).findByTestId("metric-chart");
  expect(chart.getAttribute("aria-label")).toMatch(/^Cost per task each day over the days in view, latest .* average on Nov 23$/);
  fireEvent.click(within(dialog).getByRole("button", { name: "Show as a table" }));
  const table = within(dialog).getByRole("table", { name: "Cost per task each day" });
  expect(within(table).getAllByRole("columnheader").map((h) => h.textContent)).toEqual(["Day", "Average", "Median", "Tasks"]);
  expect(within(table).getAllByRole("row")).toHaveLength(5);
});
