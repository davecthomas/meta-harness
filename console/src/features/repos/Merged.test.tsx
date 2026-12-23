import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import type { MergedPullRequests } from "../../api";
import { theme } from "../../theme";
import { changed, forget } from "../../data";
import { Merged } from "./Merged";

afterEach(() => {
  vi.unstubAllGlobals();
  forget();
});

// o/web merged only on the first day and o/api only on the last: together the trend is flat, o/web alone falls and
// o/api alone rises.
const MERGED: MergedPullRequests = {
  total: 6,
  bucket: "day",
  from: "2026-11-28",
  to: "2026-11-30",
  buckets: ["2026-11-28", "2026-11-29", "2026-11-30"],
  repos: [
    { repo: "o/web", total: 3, merged: [3, 0, 0] },
    { repo: "o/api", total: 3, merged: [0, 0, 3] },
  ],
};

const json = (body: unknown, status = 200) =>
  Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));

function show(answer: () => Promise<Response> = () => json(MERGED), props: { mine?: boolean; everyone?: boolean } = {}) {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    return answer();
  });
  render(<MantineProvider theme={theme}><MemoryRouter><Merged {...props} /></MemoryRouter></MantineProvider>);
  return asked;
}

const chart = () => screen.getByTestId("merged-chart");
const drawn = () => new Set([...chart().querySelectorAll("path[data-series]")].map((p) => p.getAttribute("data-series")));
const total = () => within(screen.getByTestId("merged-total")).getByText(/^\d+$/).textContent;
// Which way the trend line goes on screen: the y axis grows downward, so a rising trend ends higher up.
function heading(): "flat" | "rising" | "falling" {
  const line = chart().querySelector('[data-guide="trend"]')!;
  const [from, to] = [Number(line.getAttribute("y1")), Number(line.getAttribute("y2"))];
  return Math.abs(from - to) < 0.01 ? "flat" : to < from ? "rising" : "falling";
}

test("it reads the merges once in the viewer's zone and draws one series of all repos, with the trend, average and median", async () => {
  const asked = show();
  await screen.findByTestId("merged-chart");
  expect(asked).toEqual([`/v1/activity/merged?tz=${encodeURIComponent(Intl.DateTimeFormat().resolvedOptions().timeZone)}`]);
  expect(screen.getByRole("heading", { level: 2, name: "Pull requests merged" })).toBeTruthy();
  expect(total()).toBe("6");
  expect(screen.getByTestId("merged-total").textContent).toContain("Since Nov 28, 2026");
  expect(drawn()).toEqual(new Set(["all"]));
  expect(screen.getByTestId("merged-legend").textContent).toBe("All reposAverage per dayMedian per dayTrend");
  // The one series of all repos is no chip: there is nothing to hide.
  expect(within(screen.getByTestId("merged-legend")).queryByRole("button")).toBeNull();
  for (const guide of ["average", "median", "trend"]) expect(chart().querySelector(`[data-guide="${guide}"]`)).toBeTruthy();
  expect(heading()).toBe("flat");
});

test("By repo draws a series for each repo, and hiding one takes it out of the total and the trend", async () => {
  show();
  await screen.findByTestId("merged-chart");
  fireEvent.click(screen.getByRole("radio", { name: "By repo" }));
  expect(drawn()).toEqual(new Set(["o/web", "o/api"]));
  const legend = screen.getByTestId("merged-legend");
  expect(within(legend).getByRole("button", { name: "o/web" }).getAttribute("aria-pressed")).toBe("true");
  expect(total()).toBe("6");
  expect(heading()).toBe("flat");

  fireEvent.click(within(legend).getByRole("button", { name: "o/web" }));
  expect(drawn()).toEqual(new Set(["o/api"]));
  expect(total()).toBe("3");
  expect(heading()).toBe("rising");
  expect(within(screen.getByTestId("merged-legend")).getByRole("button", { name: "o/web" }).getAttribute("aria-pressed")).toBe("false");

  fireEvent.click(within(screen.getByTestId("merged-legend")).getByRole("button", { name: "Show all" }));
  fireEvent.click(within(screen.getByTestId("merged-legend")).getByRole("button", { name: "o/api" }));
  expect(total()).toBe("3");
  expect(heading()).toBe("falling");

  // All repos counts every repo again.
  fireEvent.click(screen.getByRole("radio", { name: "All repos" }));
  expect(drawn()).toEqual(new Set(["all"]));
  expect(total()).toBe("6");
});

test("Trend only draws the trend, the median and the average and none of the data, in either view", async () => {
  show();
  await screen.findByTestId("merged-chart");
  fireEvent.click(screen.getByRole("switch", { name: "Trend only" }));
  expect(drawn()).toEqual(new Set());
  for (const guide of ["average", "median", "trend"]) expect(chart().querySelector(`[data-guide="${guide}"]`)).toBeTruthy();

  fireEvent.click(screen.getByRole("radio", { name: "By repo" }));
  expect(drawn()).toEqual(new Set());
  fireEvent.click(within(screen.getByTestId("merged-legend")).getByRole("button", { name: "o/api" }));
  expect(heading()).toBe("falling");

  fireEvent.click(screen.getByRole("switch", { name: "Trend only" }));
  expect(drawn()).toEqual(new Set(["o/web"]));
});

test("the chart's numbers are a table too, a row for each repo on each day it had a merge", async () => {
  show();
  await screen.findByTestId("merged-chart");
  fireEvent.click(screen.getByRole("radio", { name: "By repo" }));
  fireEvent.click(screen.getByRole("button", { name: "Show as a table" }));
  const table = screen.getByRole("table", { name: "Pull requests merged per day" });
  expect(within(table).getAllByRole("columnheader").map((h) => h.textContent)).toEqual(["Day", "Repo", "Pull requests merged", "Total that day"]);
  expect(within(table).getAllByRole("row").map((r) => r.textContent).slice(1)).toEqual(["Nov 30o/api33", "Nov 28o/web33"]);
});

test("with no merge yet it says so, and draws no chart", async () => {
  show(() => json({ ...MERGED, total: 0, buckets: [], repos: [] }));
  expect((await screen.findByTestId("none-merged")).textContent).toBe("No pull request merged yetEach pull request Muxxy merges counts here.");
  expect(screen.queryByTestId("merged-chart")).toBeNull();
});

test("a failed read says what to do and keeps what was shown, and a task event shows a new count", async () => {
  let answer = () => json(MERGED);
  show(() => answer());
  await screen.findByTestId("merged-chart");

  answer = () => json({ detail: "the planner refused" }, 400);
  await act(async () => void (await changed({ kinds: ["task"] })));
  expect((await screen.findByTestId("read-failed")).textContent).toBe(
    "Could not read the merged pull requests: the planner refused. The page tries again in 30 seconds.",
  );
  expect(total()).toBe("6");

  answer = () => json({ ...MERGED, total: 7, repos: [{ ...MERGED.repos[0], total: 4, merged: [3, 0, 1] }, MERGED.repos[1]] });
  await act(async () => void (await changed({ kinds: ["task"], task: "t-5" })));
  await vi.waitFor(() => expect(total()).toBe("7"));
  expect(screen.queryByTestId("read-failed")).toBeNull();
});

test("an answer from a planner from before this read is a failed read, not an empty chart", async () => {
  show(() => json({ days: 334, year: 2026, total: 0, repos: [] }));
  expect((await screen.findByTestId("read-failed")).textContent).toContain("Muxxy is being updated");
  expect(screen.queryByTestId("none-merged")).toBeNull();
});

test("with mine on it asks for mine=true, says the total is of their goals, and an empty answer says so", async () => {
  const asked = show(() => json(MERGED), { mine: true, everyone: true });
  await screen.findByTestId("merged-chart");
  expect(asked).toEqual([`/v1/activity/merged?tz=${encodeURIComponent(Intl.DateTimeFormat().resolvedOptions().timeZone)}&mine=true`]);
  expect(screen.getByTestId("merged-total").textContent).toContain("Your goals, since Nov 28, 2026");
});

test("for a sysadmin with mine off the total is of all users", async () => {
  show(() => json(MERGED), { everyone: true });
  await screen.findByTestId("merged-chart");
  expect(screen.getByTestId("merged-total").textContent).toContain("All users, since Nov 28, 2026");
});

test("with mine on and nothing merged it says none of their goals has a merged pull request", async () => {
  show(() => json({ ...MERGED, total: 0, repos: [] }), { mine: true });
  expect((await screen.findByTestId("none-merged")).textContent).toContain("None of your goals has a merged pull request yet");
});
