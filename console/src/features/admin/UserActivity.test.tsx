import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import type { UserActivityAnswer } from "../../api";
import { theme } from "../../theme";
import { changed, forget } from "../../data";
import { UserActivity } from "./UserActivity";
import { UsersPage } from "./UsersPage";

afterEach(() => {
  vi.unstubAllGlobals();
  forget();
});

const ZEROS = [0, 0, 0];
const none = { merged: ZEROS, goals_started: ZEROS, documents_reviewed: ZEROS, goals_met: ZEROS, tasks_run: ZEROS, spend: ZEROS, active_users: ZEROS };
// Ana merged only on the first day and Bo only on the last: together the trend is flat, Ana alone falls and Bo alone
// rises. System, Muxxy's own goals, merged once in the middle and is never an active user.
const ACTIVITY: UserActivityAnswer = {
  bucket: "day",
  from: "2026-11-28",
  to: "2026-11-30",
  buckets: ["2026-11-28", "2026-11-29", "2026-11-30"],
  figures: [
    { key: "merged", label: "Pull requests merged", unit: "count", by_type: false },
    { key: "goals_started", label: "Goals started", unit: "count", by_type: true },
    { key: "documents_reviewed", label: "Documents reviewed", unit: "count", by_type: false },
    { key: "goals_met", label: "Goals met", unit: "count", by_type: false },
    { key: "tasks_run", label: "Tasks run", unit: "count", by_type: false },
    { key: "spend", label: "Spend", unit: "usd", by_type: false },
    { key: "active_users", label: "Active users", unit: "users", by_type: false },
  ],
  goal_types: [
    { key: "issues", label: "Issues that already exist" },
    { key: "spec", label: "A document" },
  ],
  users: [
    {
      user: "ana@example.com",
      values: { ...none, merged: [3, 0, 0], goals_started: [1, 0, 0], tasks_run: [2, 0, 0], spend: [2.5, 0, 0], active_users: [1, 0, 0] },
      by_type: { goals_started: { spec: [1, 0, 0] } },
    },
    {
      user: "bo@example.com",
      values: { ...none, merged: [0, 0, 3], goals_started: [0, 0, 2], documents_reviewed: [0, 0, 1], spend: [0, 0, 1.25], active_users: [0, 0, 1] },
      by_type: { goals_started: { issues: [0, 0, 1], spec: [0, 0, 1] } },
    },
    { user: "system", values: { ...none, merged: [0, 1, 0], spend: [0, 0.5, 0] }, by_type: { goals_started: {} } },
  ],
};

const json = (body: unknown, status = 200) =>
  Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));

function show(answer: () => Promise<Response> = () => json(ACTIVITY)) {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    return answer();
  });
  render(<MantineProvider theme={theme}><MemoryRouter><UserActivity /></MemoryRouter></MantineProvider>);
  return asked;
}

const chart = () => screen.getByTestId("activity-chart");
const legend = () => screen.getByTestId("activity-legend");
const drawn = () => new Set([...chart().querySelectorAll("path[data-series]")].map((p) => p.getAttribute("data-series")));
const tiles = () => [...screen.getByTestId("activity-totals").children].map((tile) => tile.textContent);
const tile = (label: string) => tiles().find((text) => text?.startsWith(label))?.slice(label.length);
// Which way the trend line goes on screen: the y axis grows downward, so a rising trend ends higher up.
function heading(): "flat" | "rising" | "falling" {
  const line = chart().querySelector('[data-guide="trend"]')!;
  const [from, to] = [Number(line.getAttribute("y1")), Number(line.getAttribute("y2"))];
  return Math.abs(from - to) < 0.01 ? "flat" : to < from ? "rising" : "falling";
}

test("it reads once in the viewer's zone and draws one series of all users, with a tile for each figure", async () => {
  const asked = show();
  await screen.findByTestId("activity-chart");
  expect(asked).toEqual([`/v1/sysadmin/users/activity?tz=${encodeURIComponent(Intl.DateTimeFormat().resolvedOptions().timeZone)}`]);
  expect(tiles()).toEqual([
    "Pull requests merged7",
    "Goals started3",
    "Documents reviewed1",
    "Goals met0",
    "Tasks run2",
    "Spend$4.25",
    "Active users2",
  ]);
  expect(drawn()).toEqual(new Set(["all"]));
  expect(legend().textContent).toBe("All usersAverage per dayMedian per dayTrend");
  expect(within(legend()).queryByRole("button")).toBeNull();
  for (const guide of ["average", "median", "trend"]) expect(chart().querySelector(`[data-guide="${guide}"]`)).toBeTruthy();
  expect(chart().getAttribute("aria-label")).toBe("Pull requests merged per day from Nov 28, 2026 to Nov 30, 2026, 7 in all");
  expect(heading()).toBe("flat");
});

test("By user draws a series for each user and System, and hiding one takes it out of the tiles, the total and the trend", async () => {
  show();
  await screen.findByTestId("activity-chart");
  fireEvent.click(screen.getByRole("radio", { name: "By user" }));
  expect(drawn()).toEqual(new Set(["ana@example.com", "bo@example.com", "system"]));
  expect(within(legend()).getByRole("button", { name: "System" }).getAttribute("aria-pressed")).toBe("true");

  fireEvent.click(within(legend()).getByRole("button", { name: "System" }));
  expect(heading()).toBe("flat");
  expect(tile("Pull requests merged")).toBe("6");

  fireEvent.click(within(legend()).getByRole("button", { name: "ana@example.com" }));
  expect(drawn()).toEqual(new Set(["bo@example.com"]));
  expect(heading()).toBe("rising");
  expect(tile("Pull requests merged")).toBe("3");
  expect(tile("Spend")).toBe("$1.25");
  expect(tile("Active users")).toBe("1");
  expect(chart().getAttribute("aria-label")).toContain(", 3 in all");

  // All users counts every user again.
  fireEvent.click(screen.getByRole("radio", { name: "All users" }));
  expect(drawn()).toEqual(new Set(["all"]));
  expect(tile("Pull requests merged")).toBe("7");
});

test("the figure picked is what the chart draws, as dollars for spend and once a user for active users", async () => {
  show();
  await screen.findByTestId("activity-chart");
  fireEvent.change(screen.getByLabelText("Show"), { target: { value: "spend" } });
  expect(chart().getAttribute("aria-label")).toBe("Spend per day from Nov 28, 2026 to Nov 30, 2026, $4.25 in all");

  fireEvent.change(screen.getByLabelText("Show"), { target: { value: "active_users" } });
  fireEvent.click(screen.getByRole("radio", { name: "By user" }));
  expect(chart().getAttribute("aria-label")).toBe("Active users per day from Nov 28, 2026 to Nov 30, 2026, 2 in all");
  // System is never an active user, so the legend does not name it.
  expect(names()).toEqual(["ana@example.com", "bo@example.com"]);
});

// The table's rows, each cell apart.
const rows = () => within(screen.getByRole("table", { name: "Activity per day" })).getAllByRole("row").map((r) => [...r.children].map((c) => c.textContent).join(" | "));
const names = () => within(legend()).getAllByRole("button").filter((b) => b.hasAttribute("aria-pressed")).map((b) => b.textContent);

test("the table has a row for each user on each day they did something, with every figure, and sorts by any within the day", async () => {
  // Cy worked on Bo's day, for less than Ana spent two days before.
  const cy = { user: "cy@example.com", values: { ...none, tasks_run: [0, 0, 5], spend: [0, 0, 2], active_users: [0, 0, 1] }, by_type: { goals_started: {} } };
  show(() => json({ ...ACTIVITY, users: [...ACTIVITY.users.slice(0, 2), cy, ACTIVITY.users[2]] }));
  await screen.findByTestId("activity-chart");
  fireEvent.click(screen.getByRole("radio", { name: "By user" }));
  fireEvent.click(screen.getByRole("button", { name: "Show as a table" }));
  // A user is a row, never a column, so another user makes the table longer and no wider.
  expect(rows()).toEqual([
    "Day | User | Pull requests merged | Goals started | Documents reviewed | Goals met | Tasks run | Spend",
    "Nov 30 | bo@example.com | 3 | 2 | 1 | 0 | 0 | $1.25",
    "Nov 30 | cy@example.com | 0 | 0 | 0 | 0 | 5 | $2.00",
    "Nov 29 | System | 1 | 0 | 0 | 0 | 0 | $0.50",
    "Nov 28 | ana@example.com | 3 | 1 | 0 | 0 | 2 | $2.50",
  ]);
  const by = (heading: string) => {
    fireEvent.click(within(screen.getByRole("table")).getByRole("button", { name: heading }));
    return rows().slice(1).map((r) => r.split(" | ")[1]);
  };
  expect(by("Spend")).toEqual(["cy@example.com", "bo@example.com", "System", "ana@example.com"]);
  expect(by("Pull requests merged")).toEqual(["bo@example.com", "cy@example.com", "System", "ana@example.com"]);
  expect(by("Day")).toEqual(["ana@example.com", "System", "bo@example.com", "cy@example.com"]);

  // A user hidden from the chart leaves the table too.
  fireEvent.click(within(legend()).getByRole("button", { name: "System" }));
  expect(rows().slice(1).map((r) => r.split(" | ")[1])).toEqual(["ana@example.com", "bo@example.com", "cy@example.com"]);
});

test("Hide all takes every user out of the tiles and the table, System too where the chart does not name it", async () => {
  show();
  await screen.findByTestId("activity-chart");
  fireEvent.change(screen.getByLabelText("Show"), { target: { value: "active_users" } });
  fireEvent.click(screen.getByRole("radio", { name: "By user" }));
  fireEvent.click(screen.getByRole("button", { name: "Show as a table" }));
  fireEvent.click(within(legend()).getByRole("button", { name: "Hide all" }));
  expect([tile("Pull requests merged"), tile("Spend"), tile("Active users")]).toEqual(["0", "$0.00", "0"]);
  // One press then leaves that user alone.
  fireEvent.click(within(legend()).getByRole("button", { name: "bo@example.com" }));
  expect(rows().slice(1).map((r) => r.split(" | ")[1])).toEqual(["bo@example.com"]);
  fireEvent.click(within(legend()).getByRole("button", { name: "Show all" }));
  expect(tile("Pull requests merged")).toBe("7");
});

test("the table of all users has a row for every day", async () => {
  show();
  await screen.findByTestId("activity-chart");
  fireEvent.click(screen.getByRole("button", { name: "Show as a table" }));
  expect(rows()).toEqual([
    "Day | Pull requests merged | Goals started | Documents reviewed | Goals met | Tasks run | Spend | Active users",
    "Nov 30 | 3 | 2 | 1 | 0 | 0 | $1.25 | 1",
    "Nov 29 | 1 | 0 | 0 | 0 | 0 | $0.50 | 0",
    "Nov 28 | 3 | 1 | 0 | 0 | 2 | $2.50 | 1",
  ]);
});

// The User activity tab left out a user whose pull requests had all closed without merging, beside their tasks and spend.
test("a user with none of the figure picked is named with None, and their other work is in the table", async () => {
  const cy = { user: "cy@example.com", values: { ...none, tasks_run: [0, 5, 0], spend: [0, 4, 0], active_users: [0, 1, 0] }, by_type: { goals_started: {} } };
  show(() => json({ ...ACTIVITY, users: [...ACTIVITY.users.slice(0, 2), cy, ACTIVITY.users[2]] }));
  await screen.findByTestId("activity-chart");
  fireEvent.click(screen.getByRole("radio", { name: "By user" }));
  expect(names()).toEqual(["ana@example.com", "bo@example.com", "cy@example.com: None", "System"]);
  fireEvent.click(screen.getByRole("button", { name: "Show as a table" }));
  expect(rows()).toContain("Nov 29 | cy@example.com | 0 | 0 | 0 | 0 | 5 | $4.00");
});

test("goals started is drawn by goal type too, and hiding a type takes it out of its tile", async () => {
  show();
  await screen.findByTestId("activity-chart");
  expect(screen.queryByRole("radio", { name: "By goal type" })).toBeNull();
  fireEvent.change(screen.getByLabelText("Show"), { target: { value: "goals_started" } });
  fireEvent.click(screen.getByRole("radio", { name: "By goal type" }));
  expect(drawn()).toEqual(new Set(["issues", "spec"]));
  fireEvent.click(within(legend()).getByRole("button", { name: "A document" }));
  expect(drawn()).toEqual(new Set(["issues"]));
  expect(tile("Goals started")).toBe("1");
  expect(tile("Pull requests merged")).toBe("7");

  // A figure with no goal types draws By user in place of By goal type.
  fireEvent.change(screen.getByLabelText("Show"), { target: { value: "merged" } });
  expect(screen.queryByRole("radio", { name: "By goal type" })).toBeNull();
  expect(drawn()).toEqual(new Set(["ana@example.com", "bo@example.com", "system"]));
});

test("Trend only draws the trend, the median and the average and none of the data", async () => {
  show();
  await screen.findByTestId("activity-chart");
  fireEvent.click(screen.getByRole("switch", { name: "Trend only" }));
  expect(drawn()).toEqual(new Set());
  for (const guide of ["average", "median", "trend"]) expect(chart().querySelector(`[data-guide="${guide}"]`)).toBeTruthy();
  fireEvent.click(screen.getByRole("switch", { name: "Trend only" }));
  expect(drawn()).toEqual(new Set(["all"]));
});

// Two of three Muxxy devs have a score: Cy has none yet, so the planner sends no line for them.
const TRUST = { bar: 75, trusted: 1, devs: [{ user: "ana@example.com", level: "trusted" as const, shares: [null, 67, 80] }, { user: "dee@example.com", level: "reviewed" as const, shares: [50, 60, 60] }] };

test("Trust score draws a line per Muxxy dev who has one, and one at the score the service says makes a dev trusted", async () => {
  vi.stubGlobal("fetch", () => json({ ...ACTIVITY, trust: TRUST }));
  render(<MantineProvider theme={theme}><MemoryRouter><UserActivity devs={3} /></MemoryRouter></MantineProvider>);
  await screen.findByTestId("activity-chart");
  expect(tile("Trusted devs")).toBe("1 of 3");
  fireEvent.change(screen.getByLabelText("Show"), { target: { value: "trust" } });

  const scores = screen.getByTestId("trust-chart");
  const lines = () => new Set([...scores.querySelectorAll("path[data-series]")].map((path) => path.getAttribute("data-series")));
  expect(lines()).toEqual(new Set(["ana@example.com", "dee@example.com"]));
  // The line lies as far between Dee's 60 and Ana's 80 as the served 75 does.
  const height = (user: string) => Number(scores.querySelector(`path[data-series="${user}"]`)!.getAttribute("d")!.trim().split(/[\s,LM]+/).at(-1));
  const [low, high] = [height("dee@example.com"), height("ana@example.com")];
  const guide = scores.querySelector('[data-guide="average"]')!;
  expect(Number(guide.getAttribute("y1"))).toBeCloseTo(low + (high - low) * 0.75, 1);
  expect(guide.getAttribute("y2")).toBe(guide.getAttribute("y1"));
  expect(screen.getByTestId("trust-legend").textContent).toContain("Trusted at 75%");
  // Scores do not add up: the table gives each one, and no total. Ana has no score on the first day, so no row.
  fireEvent.click(screen.getByRole("button", { name: "Show as a table" }));
  expect(within(screen.getByRole("table")).getAllByRole("row").map((row) => row.textContent)).toEqual([
    "DayMuxxy devTrust score",
    "Nov 30ana@example.com80%",
    "Nov 30dee@example.com60%",
    "Nov 29ana@example.com67%",
    "Nov 29dee@example.com60%",
    "Nov 28dee@example.com50%",
  ]);

  fireEvent.click(within(screen.getByTestId("trust-legend")).getByRole("button", { name: "dee@example.com" }));
  expect(lines()).toEqual(new Set(["ana@example.com"]));
  expect(tile("Pull requests merged"), "hiding a dev's line leaves the tiles as they were").toBe("7");
});

test("with no Muxxy dev scored yet, Trust score says so", async () => {
  show(() => json({ ...ACTIVITY, trust: { bar: 75, trusted: 0, devs: [] } }));
  await screen.findByTestId("activity-chart");
  fireEvent.change(screen.getByLabelText("Show"), { target: { value: "trust" } });
  expect(screen.getByText("No Muxxy dev has a score yet.")).toBeTruthy();
  expect(tile("Trusted devs")).toBe("0");
});

test("with no activity yet it says so and draws no chart, and a failed read says what to do and keeps what was shown", async () => {
  let answer = () => json({ ...ACTIVITY, buckets: [], users: [] });
  show(() => answer());
  expect((await screen.findByTestId("no-activity")).textContent).toContain("No activity yet");
  expect(screen.queryByTestId("activity-chart")).toBeNull();

  answer = () => json(ACTIVITY);
  await act(async () => void (await changed({ kinds: ["goal"] })));
  await screen.findByTestId("activity-chart");
  answer = () => json({ detail: "the planner refused" }, 400);
  await act(async () => void (await changed({ kinds: ["task"] })));
  expect((await screen.findByTestId("read-failed")).textContent).toBe(
    "Could not read each user's activity: the planner refused. The page tries again in 30 seconds.",
  );
  expect(tile("Pull requests merged")).toBe("7");
});

test("an answer from a planner from before this read is a failed read, not an empty chart", async () => {
  show(() => json({ users: [], totals: {} }));
  expect((await screen.findByTestId("read-failed")).textContent).toContain("Muxxy is being updated");
  expect(screen.queryByTestId("no-activity")).toBeNull();
});

test("the Users page has a User activity tab beside Users", async () => {
  vi.stubGlobal("fetch", (url: string) => json(url.startsWith("/v1/sysadmin/users/activity") ? ACTIVITY : url === "/v1/me" ? { identity: "dave@example.com" } : { users: [], domains: [] }));
  render(<MantineProvider theme={theme}><MemoryRouter initialEntries={["/sysadmin/users?tab=activity"]}><UsersPage /></MemoryRouter></MantineProvider>);
  expect(screen.getAllByRole("tab").map((t) => t.textContent)).toEqual(["Users", "Invites", "User activity"]);
  expect(screen.getByRole("tab", { name: "User activity" }).getAttribute("aria-selected")).toBe("true");
  await screen.findByTestId("activity-chart");
});
