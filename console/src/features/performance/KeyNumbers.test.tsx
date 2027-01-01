// Created by Muxxy in run t-2a266c676d9c:run-2 on harness:pi-careful/claude:claude-opus-5-5.

import { act, fireEvent, render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import { KeyNumbers } from "./KeyNumbers";
import { bucketFor } from "./MetricChart";

afterEach(() => vi.unstubAllGlobals());

const BOTH = (average: number, median: number, count: number) => ({ average, median, count });
const RATES = {
  dollar_hours_per_completed_task: -0.004,
  tries_to_green: -0.05,
  first_try_green: -0.03,
  cost_per_task: -0.12,
  cost_per_pull_request: 0.001,
  cost_per_goal: 0.4,
  rank: 0.5,
};
const NUMBERS = {
  since: "", until: "", tasks: 60, merged: 56,
  cost_per_task: BOTH(4, 3.5, 56), cost_per_pull_request: BOTH(5, 4.5, 56), cost_per_goal: BOTH(12, 11, 11),
  dollar_hours_per_completed_task: BOTH(0.2, 0.15, 56), tries_to_green: BOTH(1.5, 1, 56),
  first_try_green: { rate: 0.54, count: 30, of: 56 }, total_usd: "240.00", wasted_usd: "0.00", review_loop_usd: "0.00", hours: 30,
  leaderboard: {
    metric: "dollar-hours per successful task", rank: 1, of: 2, multiple_of_best: 1, tasks: 56,
    rows: [{ rank: 1, harness: "Muxxy", model: "", skills: "", value: 0.2, muxxy: true }, { rank: 2, harness: "pi", model: "opus", skills: "small", value: 1.2, muxxy: false }],
  },
  rates: RATES,
};

// The seven boxes, by their test ids, in the order the page shows them.
const BOXES = ["dollar-hours", "board-rank", "tries-to-green", "first-try-green", "cost-per-task", "cost-per-pr", "cost-per-goal"];

function show(numbers: unknown = NUMBERS, from = "2026-11-18", to = "2026-11-24") {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    return Promise.resolve(new Response(JSON.stringify(numbers), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  render(<MantineProvider theme={theme}><MemoryRouter><KeyNumbers from={from} to={to} /></MemoryRouter></MantineProvider>);
  return asked;
}

// What a box's rate says, the color of its arrow, and which arrow it is.
function rateOf(testid: string): { said: string; color: string; arrow: string } {
  const found = screen.getByTestId(testid).querySelector("[data-rate]");
  const color = /color-(\w+)|: (dimmed)/.exec(found?.querySelector("[aria-hidden]")?.getAttribute("style") ?? "");
  const arrow = /tabler-icon-([\w-]+)/.exec(found?.querySelector("svg")?.getAttribute("class") ?? "");
  return { said: found?.textContent ?? "", color: color?.[1] ?? color?.[2] ?? "", arrow: arrow?.[1] ?? "" };
}

test("a range over five weeks counts a week at a time, for the boxes and the chart alike", () => {
  expect(bucketFor("2026-11-18", "2026-11-24")).toBe("day");
  expect(bucketFor("2026-10-21", "2026-11-24")).toBe("day");
  expect(bucketFor("2026-10-20", "2026-11-24")).toBe("week");
});

test("each of the seven boxes shows its rate per day, green the good way and red the other", async () => {
  const asked = show();
  await screen.findByTestId("dollar-hours");
  expect(asked).toContain("/v1/performance?from=2026-11-18&to=2026-11-24&bucket=day");

  expect(rateOf("dollar-hours")).toEqual({ said: "Falling 0.004 per day", color: "teal", arrow: "trending-down" });
  // A move toward first place is a rise, with an up arrow, and good.
  expect(rateOf("board-rank")).toEqual({ said: "Rising 0.5 places per day", color: "teal", arrow: "trending-up" });
  expect(rateOf("tries-to-green")).toEqual({ said: "Falling 0.05 per day", color: "teal", arrow: "trending-down" });
  // Fewer tasks merged on the first try is worse.
  expect(rateOf("first-try-green")).toEqual({ said: "Falling 3% per day", color: "red", arrow: "trending-down" });
  expect(rateOf("cost-per-task")).toEqual({ said: "Falling $0.12 per day", color: "teal", arrow: "trending-down" });
  expect(rateOf("cost-per-pr")).toEqual({ said: "Flat", color: "dimmed", arrow: "arrow-right" });
  expect(rateOf("cost-per-goal")).toEqual({ said: "Rising $0.40 per day", color: "red", arrow: "trending-up" });

  // A box keeps its median and average side by side, then the rate, then the note.
  expect(screen.getByTestId("cost-per-task").textContent).toBe("Cost per task$3.50median$4.00averageFalling $0.12 per day56 tasks");
  expect(screen.getByTestId("first-try-green").textContent).toBe("Merged on the first try54%Falling 3% per day30 of 56 merged tasks");
  expect(screen.getByTestId("board-rank").textContent).toBe("Rank on dollar-hours1 of 2Rising 0.5 places per dayThe cheapest, at 0.20 · Show the leaderboard");
  // Four boxes, then three.
  expect([...screen.getByTestId("key-numbers").children].map((box) => box.getAttribute("data-testid"))).toEqual(BOXES);
});

test("on a range over five weeks each rate and each i is per week", async () => {
  const asked = show(NUMBERS, "2026-09-01", "2026-11-29");
  await screen.findByTestId("dollar-hours");
  expect(asked).toContain("/v1/performance?from=2026-09-01&to=2026-11-29&bucket=week");
  for (const box of BOXES) expect(rateOf(box).said).toMatch(/per week$|^Flat$/);
  act(() => screen.getByRole("button", { name: "About Cost per goal" }).focus());
  expect((await screen.findByRole("tooltip")).textContent).toContain(
    "For the rate, Muxxy takes each week's average and finds the straight line that fits them best. The rate is how much that line moves in a week.",
  );
});

test("with no trend, or from a server with no rates, a box shows its number and note with no rate", async () => {
  const none = Object.fromEntries(Object.keys(RATES).map((key) => [key, null]));
  show({ ...NUMBERS, rates: none });
  await screen.findByTestId("dollar-hours");
  expect(screen.getByTestId("key-numbers").querySelector("[data-rate]")).toBeNull();
  expect(screen.getByTestId("cost-per-goal").textContent).toBe("Cost per goal$11.00median$12.00average11 goals");
  expect(screen.getByTestId("first-try-green").textContent).toBe("Merged on the first try54%30 of 56 merged tasks");
});

test("a server with no rates leaves every box without one", async () => {
  const { rates: _, ...before } = NUMBERS;
  show(before);
  await screen.findByTestId("dollar-hours");
  expect(screen.getByTestId("key-numbers").querySelector("[data-rate]")).toBeNull();
  expect(screen.getByTestId("tries-to-green").textContent).toBe("Tries until merged1median1.5average56 merged tasks");
});

const INFO: Record<string, string> = {
  "Dollar-hours per successful task":
    "For each run, Muxxy multiplies its cost in dollars by its length in hours. The average adds these up for all tasks, then divides by how many tasks succeeded. A task counts as one success when its checks passed and it merged, and as half when only one of those is true. The median is the merged task in the middle. Lower is better. For the rate, Muxxy takes each day's average and finds the straight line that fits them best. The rate is how much that line moves in a day.",
  "Rank on dollar-hours":
    "Muxxy puts its average dollar-hours in a list with the coding tools and models on the leaderboard, cheapest first. The rank is its place in that list, so 1 is the cheapest. For the rate, Muxxy takes each day's rank and finds the straight line that fits them best. The rate is how much that line moves in a day. Rising means moving toward 1.",
  "Tries until merged":
    "Muxxy counts the runs each merged task took: its first run plus each fix run. Review runs do not count. The average is all those runs divided by the number of merged tasks. The median is the task in the middle. 1 means a task merged with no fix. For the rate, Muxxy takes each day's average and finds the straight line that fits them best. The rate is how much that line moves in a day.",
  "Merged on the first try":
    "Muxxy counts the merged tasks that needed no fix run, then divides by all merged tasks. Higher is better. For the rate, Muxxy takes each day's share and finds the straight line that fits them best. The rate is how much that line moves in a day.",
  "Cost per task":
    "Muxxy adds up what each task's runs cost: coding, fixes and reviews. It counts each task whose last run finished in these days, merged or not. The average is the total divided by the number of tasks. The median is the task in the middle. For the rate, Muxxy takes each day's average and finds the straight line that fits them best. The rate is how much that line moves in a day.",
  "Cost per pull request":
    "Muxxy adds up what each task's runs cost, for tasks that opened a pull request. The average is the total divided by the number of those tasks. The median is the task in the middle. For the rate, Muxxy takes each day's average and finds the straight line that fits them best. The rate is how much that line moves in a day.",
  "Cost per goal":
    "Muxxy adds up what each goal's tasks cost, with planning. It counts the tasks whose last run finished in these days. The average is the total divided by the number of goals. The median is the goal in the middle. For the rate, Muxxy takes each day's average and finds the straight line that fits them best. The rate is how much that line moves in a day.",
};

test("every box's i says how its number and its rate are worked out, and pressing it never opens the chart", async () => {
  const asked = show();
  await screen.findByTestId("dollar-hours");
  for (const [label, text] of Object.entries(INFO)) {
    const info = screen.getByRole("button", { name: `About ${label}` });
    fireEvent.click(info);
    fireEvent.keyDown(info, { key: "Enter" });
    act(() => info.focus());
    expect(await screen.findByText(text)).toBeTruthy();
    act(() => info.blur());
  }
  expect(screen.queryByTestId("metric-dialog")).toBeNull();
  expect(asked.some((url) => url.startsWith("/v1/performance/series"))).toBe(false);
});
