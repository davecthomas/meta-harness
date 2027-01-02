import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import type { Costs } from "../../api";
import { theme } from "../../theme";
import { axisTicks, bucketLabel, hourMark, seriesColor } from "../../components/SeriesChart";
import { composition } from "./GoalCosts";
import { CostExplorer, PerformancePage, costLabel, rangeDays } from "./PerformancePage";

afterEach(() => {
  vi.unstubAllGlobals();
  // Where a closed notice is remembered.
  window.localStorage.clear();
});

const COSTS: Costs = {
  from: "2026-11-09", to: "2026-11-11", bucket: "day", group_by: "source",
  buckets: ["2026-11-09", "2026-11-10", "2026-11-11"],
  series: [{ key: "model", usd: [0, 3.25, 1.26], total: 4.51 }, { key: "cloud", usd: [0, 4.2, 0], total: 4.2 }],
  totals: [0, 7.45, 1.26],
  trend: { slope: 0.63, start: 2.27, end: 3.53 },
  total: 8.71, daily_average: 2.9033, previous_total: 4, change_percent: 117.8, projected_month: 105.9, delivered: 1, per_delivered: 8.71,
  active_users: 2, user_days: 3, per_active_user: 2.9,
  rates: { total: 1.89, daily_average: 0.63, projected_month: 18.9, per_delivered: -0.4, per_active_user: 0.2 },
  top_tasks: [{ task_id: "t-1", title: "Fix it", usd: 3.25 }],
  labels: {}, choices: { source: ["cloud", "model"], kind: ["planning", "review", "task"], goal: ["g-a"], repo: ["o/r"], model: ["claude-opus-5-5", "claude-sonnet-5"] },
  sources: {
    model: { configured: true, note: "What model calls cost, from each run's grant." },
    cloud: { configured: false, note: "Not connected: turn on the billing export to BigQuery and set MH_BILLING_EXPORT_TABLE." },
    temporal: { configured: false, note: "Temporal runs on the VM, so its cost is inside Compute Engine's, under cloud." },
  },
  scope: "all",
};

const GOAL_COSTS = {
  from: "",
  to: "",
  kinds: ["planning", "task", "review", "fix", "writing", "narratives"],
  goals: [
    { goal_id: "g-a", title: "Saves", status: "met", total: 10, parts: { planning: 1, task: 6, review: 2, fix: 1 } },
    // Still running: not part of the average while a completed goal is.
    { goal_id: "g-b", title: "Exports", status: "active", total: 40, parts: { task: 40 } },
  ],
};

const NUMBERS = {
  since: "",
  until: "",
  tasks: 12,
  merged: 9,
  cost_per_task: { average: 5.6667, median: 4.5, count: 12 },
  cost_per_pull_request: { average: 6.25, median: 5, count: 10 },
  cost_per_goal: { average: 34, median: 30, count: 2 },
  dollar_hours_per_completed_task: { average: 2.345, median: 1.5, count: 9 },
  tries_to_green: { average: 1.4, median: 1, count: 9 },
  first_try_green: { rate: 0.6667, count: 6, of: 9 },
  total_usd: "68.00",
  wasted_usd: "11.00",
  review_loop_usd: "20.00",
  hours: 14.5,
};

// asked: the cost reads only, as the tests below count them; the key numbers answer beside them.
function show(costs: Costs, path = "/performance", numbers: unknown = NUMBERS, all: string[] = []) {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    // No outside system is down (components/Outside.tsx reads it on every page).
    if (url === "/v1/outside") return Promise.resolve(new Response(JSON.stringify({ down: [], checked_at: "" }), { status: 200, headers: { "Content-Type": "application/json" } }));
    all.push(url);
    if (url.startsWith("/v1/performance")) return Promise.resolve(new Response(JSON.stringify(numbers), { status: 200, headers: { "Content-Type": "application/json" } }));
    if (url.startsWith("/v1/costs/goals")) return Promise.resolve(new Response(JSON.stringify(GOAL_COSTS), { status: 200, headers: { "Content-Type": "application/json" } }));
    asked.push(url);
    return Promise.resolve(new Response(JSON.stringify(costs), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  render(<MantineProvider theme={theme}><MemoryRouter initialEntries={[path]}><PerformancePage /></MemoryRouter></MantineProvider>);
  return asked;
}

test("the axis steps are round, a range ends today, and a series keeps its color whatever is filtered", () => {
  expect(axisTicks(7.45)).toEqual([0, 2, 4, 6, 8]);
  expect(axisTicks(0.4)).toEqual([0, 0.1, 0.2, 0.3, 0.4]);
  expect(axisTicks(0)).toEqual([0, 1]);
  expect(rangeDays(7, new Date("2026-11-11T15:00:00Z"))).toEqual({ from: "2026-11-05", to: "2026-11-11" });
  expect(bucketLabel("2026-11-09", "day")).toBe("Nov 9");
  const order = ["cloud", "model"];
  expect(seriesColor("model", order)).toBe("var(--series-2)");
  expect(seriesColor("model", order)).toBe(seriesColor("model", order.slice()));
  expect(seriesColor("other", order)).toContain("gray");
  expect(costLabel("cloud", COSTS)).toBe("Cloud");
  expect(costLabel("Compute Engine", { labels: {}, group_by: "kind" }, "cloud")).toBe("Compute Engine");
  expect(costLabel("task", { labels: {}, group_by: "model" })).toBe("task");
});

test("the page says what the work costs, under the old name nowhere", async () => {
  show(COSTS);
  expect(await screen.findByRole("heading", { name: "Muxxy Performance Over the Past 7 Days" })).toBeTruthy();
  expect(document.body.textContent).not.toMatch(/meta-harness/i);
});

test("an admin sees the AI costs' totals, the chart with its trend, where the money went and where they come from", async () => {
  const asked = show(COSTS);
  const stats = await screen.findByTestId("cost-stats");
  expect(stats.textContent).toContain("$8.71");
  expect(stats.textContent).toContain("Nov 9, 2026 to Nov 11, 2026");
  expect(stats.textContent).toContain("$2.90");
  expect(stats.textContent).toContain("Change from the 3 days before");
  expect(stats.textContent).toContain("+117.8%");
  expect(stats.textContent).toContain("$4.00 in the 3 days before");
  expect(stats.textContent).toContain("$105.90");
  // Each dollar figure says which way it is heading and how fast.
  expect(stats.textContent).toContain("Rising $1.89 per day");
  expect(stats.textContent).toContain("Rising $0.63 per day");
  expect(stats.textContent).toContain("Rising $18.90 per day");
  expect(stats.textContent).toContain("Falling $0.40 per day");
  expect(stats.textContent).toContain("Cost per active user per day$2.90Rising $0.20 per day2 users worked on goals");
  expect(stats.querySelectorAll('[data-rate="rising"]').length).toBe(4);
  expect(stats.querySelectorAll('[data-rate="falling"]').length).toBe(1);
  // Performance is the AI costs: the cloud bill is on the sysadmin's Costs page.
  expect(asked[0]).toMatch(/^\/v1\/costs\?from=\d{4}-\d\d-\d\d&to=\d{4}-\d\d-\d\d&bucket=day&group_by=model&source=model$/);
  // With no range in the address, the page shows the last 7 days.
  const [from, to] = [/from=([\d-]+)/.exec(asked[0])![1], /to=([\d-]+)/.exec(asked[0])![1]];
  expect((Date.parse(to) - Date.parse(from)) / 86_400_000).toBe(6);
  expect(screen.getByRole("radio", { name: "7 days" }).getAttribute("aria-checked") ?? (screen.getByRole("radio", { name: "7 days" }) as HTMLInputElement).checked.toString()).toBe("true");

  // The chart opens as stacked areas, a band per series; Bars draws a segment per series in each day, and Table
  // the numbers. The browser keeps the pick.
  const chart = screen.getByTestId("cost-chart");
  expect(chart.getAttribute("data-view")).toBe("area");
  expect(chart.querySelectorAll("path[data-series]").length).toBe(2);
  expect(chart.querySelector('[data-guide="trend"]')).toBeTruthy();
  fireEvent.click(screen.getByRole("radio", { name: "Bars" }));
  expect(screen.getByTestId("cost-chart").getAttribute("data-view")).toBe("bar");
  expect(screen.getByTestId("cost-chart").querySelectorAll("path[data-series]").length).toBe(3);
  fireEvent.click(screen.getByRole("radio", { name: "Table" }));
  expect(screen.queryByTestId("cost-chart")).toBeNull();
  expect(within(screen.getByTestId("chart-table")).getAllByRole("columnheader").map((h) => h.textContent)).toEqual(["Day", "Model", "Cost", "Total that day"]);
  expect(window.localStorage.getItem("mh:cost-chart-view")).toBe("table");
  fireEvent.click(screen.getByRole("radio", { name: "Area" }));
  expect(screen.getByTestId("cost-legend").textContent).toBe("AICloudShow allHide allTrend");
  const breakdown = screen.getByTestId("cost-breakdown").textContent ?? "";
  expect(breakdown).toContain("AI$4.51 52%");
  expect(breakdown).toContain("Cloud$4.20 48%");
  expect(screen.getByTestId("cost-breakdown-total").textContent).toBe("Total$8.71");
  expect(screen.getByTestId("top-tasks-total").textContent).toBe("Total of these 1$3.25");
  expect(screen.getByRole("link", { name: "Fix it" }).getAttribute("href")).toBe("/tasks/t-1?tab=spend");
  expect(screen.getByTestId("cost-sources").textContent).toContain("What model calls cost, from each run's grant.");
  expect(screen.getByTestId("cost-sources").textContent).not.toContain("billing export");
  expect(screen.queryByTestId("own-scope")).toBeNull();

  // Hovering a bucket lists every series in it.
  fireEvent.pointerEnter(screen.getByTestId("cost-chart").querySelectorAll("rect")[1]);
  const tip = await screen.findByRole("tooltip");
  expect(tip.textContent).toContain("Nov 10");
  expect(tip.textContent).toContain("$7.45Total");
  expect(tip.textContent).toContain("$4.20Cloud");
});

test("Performance has AI's breakdowns and filters, and no switch to the cloud bill", async () => {
  const asked = show(COSTS, "/performance?category=ai&by=model&model=claude-opus-5-5&goal=g-a");
  await screen.findByTestId("cost-stats");
  expect(asked[0]).toContain("group_by=model");
  expect(asked[0]).toContain("model=claude-opus-5-5");
  expect(asked[0]).toContain("goal=g-a");
  expect(asked[0]).toContain("source=model");
  const breakdowns = [...(screen.getByLabelText("Break down by") as HTMLSelectElement).options].map((o) => o.textContent);
  expect(breakdowns).toEqual(["By model", "By run type", "By activity", "By goal", "By repository", "By user", "By label", "By pull request outcome"]);
  expect(screen.queryByText("Kind of work")).toBeNull();
  // A filter with a value stays, so it can be cleared, though it has one choice.
  expect(screen.getAllByLabelText("Goal").some((e) => e.tagName === "INPUT")).toBe(true);

  expect(screen.queryByRole("radio", { name: "Cloud" })).toBeNull();
  expect(screen.queryByRole("radio", { name: "All costs" })).toBeNull();
});

test("the breakdown, bucket and filters are asked for from the URL", async () => {
  const asked = show(COSTS, "/performance?range=7&bucket=week&category=ai&by=model&goal=g-a");
  await screen.findByTestId("cost-stats");
  expect(asked[0]).toContain("bucket=week&group_by=model");
  expect(asked[0]).toContain("goal=g-a");

  fireEvent.change(screen.getByLabelText("Break down by"), { target: { value: "repo" } });
  await waitFor(() => expect(asked[asked.length - 1]).toContain("group_by=repo"));
});

test("a regular user is told they see their own model costs, with no sources and no source breakdown", async () => {
  show({ ...COSTS, scope: "own", group_by: "kind", series: [{ key: "task", usd: [0, 1, 0.25], total: 1.25 }], sources: { model: COSTS.sources.model } }, "/costs?by=run");
  expect((await screen.findByTestId("own-scope")).textContent).toContain("the goals you created");
  expect(screen.queryByTestId("cost-sources")).toBeNull();
  await waitFor(() => expect(screen.queryByRole("radio", { name: "Cloud" })).toBeNull());
  const options = [...(screen.getByLabelText("Break down by") as HTMLSelectElement).options].map((o) => o.value);
  expect(options).toEqual(["model", "run", "activity", "goal", "repo", "operator", "label", "outcome"]);
});

test("a regular user sees the key numbers and the goal costs of their own goals, for the range they pick", async () => {
  const all: string[] = [];
  const board = {
    metric: "dollar-hours per successful task", rank: 2, of: 2, multiple_of_best: 2, tasks: 9,
    rows: [{ rank: 1, harness: "pi", model: "opus", skills: "small", value: 1.17, muxxy: false }, { rank: 2, harness: "Muxxy", model: "", skills: "", value: 2.345, muxxy: true }],
  };
  show({ ...COSTS, scope: "own" }, "/performance", { ...NUMBERS, leaderboard: board }, all);
  expect((await screen.findByTestId("own-scope")).textContent).toBe(
    "This page shows the goals you created: what their model calls cost and how their tasks went. An admin sees every goal's cost.",
  );
  // The API holds both reads to the person's own goals: the page shows what it serves.
  expect((await screen.findByTestId("dollar-hours")).textContent).toContain("1.50median");
  expect((await screen.findByTestId("goal-costs")).textContent).toContain("Goal Cost Composition");
  // The words say the figures are theirs, not every user's.
  expect(screen.getByTestId("key-numbers-note").textContent).toBe(
    "12 tasks of your goals finished in this range, 9 merged. $68.00 spent: $20.00 in review and fix runs, $0.00 on planning, and $11.00 on tasks that did not merge.",
  );
  expect(screen.getByTestId("board-bar-muxxy").textContent).toContain("Muxxy on your goals");
  const week = rangeDays(7);
  expect(all).toContain(`/v1/performance?from=${week.from}&to=${week.to}&bucket=day`);
  expect(all).toContain(`/v1/costs/goals?from=${week.from}&to=${week.to}`);

  const month = rangeDays(30);
  fireEvent.click(screen.getByRole("radio", { name: "30 days" }));
  await waitFor(() => expect(all).toContain(`/v1/performance?from=${month.from}&to=${month.to}&bucket=day`));
  await waitFor(() => expect(all).toContain(`/v1/costs/goals?from=${month.from}&to=${month.to}`));
  expect(screen.getByTestId("own-scope")).toBeTruthy();
});

test("whose goals the page shows, once closed, stays closed when the page is drawn again", async () => {
  show({ ...COSTS, scope: "own" });
  fireEvent.click(within(await screen.findByTestId("own-scope")).getByRole("button", { name: "Close" }));
  expect(screen.queryByTestId("own-scope")).toBeNull();
  cleanup();

  show({ ...COSTS, scope: "own" });
  await screen.findByTestId("key-numbers-note");
  expect(screen.queryByTestId("own-scope")).toBeNull();
});

// A range of November, for the Records start note.
const NOVEMBER = "/performance?range=custom&from=2026-11-01&to=2026-11-30";

test("a range that starts before the first record says when the records start", async () => {
  show(COSTS, NOVEMBER, { ...NUMBERS, first_record: "2026-11-10" });
  expect((await screen.findByTestId("records-start")).textContent).toBe("Records start Nov 10");
});

test("a range that starts on or after the first record has no Records start note", async () => {
  show(COSTS, NOVEMBER, { ...NUMBERS, first_record: "2026-10-20" });
  await screen.findByTestId("key-numbers-note");
  expect(screen.queryByTestId("records-start")).toBeNull();
});

test("a regular user is told when their own records start, since their figures start there too", async () => {
  show({ ...COSTS, scope: "own" }, NOVEMBER, { ...NUMBERS, first_record: "2026-11-10" });
  await screen.findByTestId("own-scope");
  expect((await screen.findByTestId("records-start")).textContent).toBe("Records start Nov 10");
});

test("a new range keeps the totals, the key numbers and the goal costs on screen until its answers land", async () => {
  const month = rangeDays(30).from;
  let release!: () => void;
  const out = new Promise<void>((done) => (release = done));
  const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
  vi.stubGlobal("fetch", async (url: string) => {
    if (url === "/v1/outside") return json({ down: [], checked_at: "" });
    if (url.includes(`from=${month}`)) await out;
    if (url.startsWith("/v1/performance")) return json(url.includes(`from=${month}`) ? { ...NUMBERS, tasks: 40 } : NUMBERS);
    if (url.startsWith("/v1/costs/goals")) return json(GOAL_COSTS);
    return json(url.includes(`from=${month}`) ? { ...COSTS, total: 30.5 } : COSTS);
  });
  render(<MantineProvider theme={theme}><MemoryRouter initialEntries={["/performance"]}><PerformancePage /></MemoryRouter></MantineProvider>);
  await screen.findByTestId("goal-costs");
  await screen.findByTestId("key-numbers-note");
  expect(screen.getByTestId("cost-stats").textContent).toContain("$8.71");

  fireEvent.click(screen.getByRole("radio", { name: "30 days" }));
  expect(screen.getByTestId("cost-stats").textContent).toContain("$8.71");
  expect(screen.getByTestId("key-numbers-note").textContent).toContain("12 tasks finished");
  expect(screen.getByTestId("goal-costs")).toBeTruthy();
  release();
  await waitFor(() => expect(screen.getByTestId("cost-stats").textContent).toContain("$30.50"));
  await waitFor(() => expect(screen.getByTestId("key-numbers-note").textContent).toContain("40 tasks finished"));
});

test("AI costs are filtered and broken down by the issue's label and by what became of the pull request", async () => {
  const byOutcome = {
    ...COSTS,
    group_by: "outcome",
    series: [{ key: "merged", usd: [0, 3.25, 0], total: 3.25 }, { key: "closed", usd: [0, 0, 1.25], total: 1.25 }],
    choices: { ...COSTS.choices, label: ["bug", "saves"], outcome: ["closed", "merged"] },
  };
  const asked = show(byOutcome, "/performance?category=ai&by=outcome&label=bug&outcome=merged,closed");
  const breakdown = await screen.findByTestId("cost-breakdown");
  expect(asked[0]).toContain("group_by=outcome");
  expect(asked[0]).toContain("label=bug");
  expect(asked[0]).toContain("outcome=merged%2Cclosed");
  expect(breakdown.textContent).toContain("Merged$3.25");
  expect(breakdown.textContent).toContain("Closed without merging$1.25");
  expect(screen.getAllByLabelText("Label").some((e) => e.tagName === "INPUT")).toBe(true);
  expect(screen.getAllByLabelText("Pull request").some((e) => e.tagName === "INPUT")).toBe(true);
  expect(costLabel("", { labels: {}, group_by: "label" })).toBe("No label");
  expect(costLabel("none", { labels: {}, group_by: "outcome" })).toBe("No pull request");

});

test("the cloud costs break the bill down by the service billed", async () => {
  const cloud = { ...COSTS, group_by: "kind", series: [{ key: "Compute Engine", usd: [1, 1.2, 1.1], total: 3.3 }, { key: "Cloud Run", usd: [0.1, 0.1, 0.1], total: 0.3 }], sources: { ...COSTS.sources, cloud: { configured: true, harvested_at: "2026-11-23T10:00:00Z", note: "The Google Cloud bill, by service. It comes from the billing export." } } };
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    if (url === "/v1/outside") return Promise.resolve(new Response(JSON.stringify({ down: [], checked_at: "" }), { status: 200, headers: { "Content-Type": "application/json" } }));
    asked.push(url);
    return Promise.resolve(new Response(JSON.stringify(cloud), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  render(<MantineProvider theme={theme}><MemoryRouter><CostExplorer fixed="cloud" /></MemoryRouter></MantineProvider>);
  const breakdown = await screen.findByTestId("cost-breakdown");
  expect(asked[0]).toContain("group_by=kind");
  expect(asked[0]).toContain("source=cloud");
  expect(breakdown.textContent).toContain("Compute Engine$3.30");
  expect(screen.getByTestId("cost-legend").textContent).toContain("Cloud Run");
  expect(screen.queryByLabelText("Source")).toBeNull();
  // Where the cloud figures come from, and not the model calls' source.
  expect(screen.getByTestId("cost-sources").textContent).toContain("billing export");
  expect(screen.getByTestId("cost-sources").textContent).not.toContain("each run's grant");
});

test("too little spent before shows no percentage, and says why", async () => {
  show({ ...COSTS, previous_total: 0.004, change_percent: null });
  const stats = await screen.findByTestId("cost-stats");
  expect(stats.textContent).toContain("Change from the 3 days before–$0.00 in the 3 days before: too little to compare");
});

test("the key numbers are large, each a median and an average, for the days in view", async () => {
  const all: string[] = [];
  show(COSTS, "/performance?range=7", NUMBERS, all);

  const key = await screen.findByTestId("dollar-hours");
  expect(key.textContent).toContain("Dollar-hours per successful task");
  expect(key.textContent).toContain("1.50median");
  expect(key.textContent).toContain("2.35average");
  expect(key.textContent).toContain("9 merged tasks");
  expect(screen.getByTestId("cost-per-task").textContent).toContain("$4.50median");
  expect(screen.getByTestId("cost-per-pr").textContent).toContain("$6.25average");
  expect(screen.getByTestId("cost-per-goal").textContent).toContain("2 goals");
  expect(screen.getByTestId("key-numbers-note").textContent).toContain("12 tasks finished in this range, 9 merged");
  // The numbers follow the page's own time filter, and sit under it.
  expect(all.some((url) => /^\/v1\/performance\?from=\d{4}-\d\d-\d\d&to=\d{4}-\d\d-\d\d&bucket=day$/.test(url))).toBe(true);
  const range = screen.getByRole("radiogroup", { name: "Range" });
  expect(range.compareDocumentPosition(key) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(screen.getByTestId("tries-to-green").textContent).toContain("1median");
  expect(screen.getByTestId("tries-to-green").textContent).toContain("1.4average");
  expect(screen.getByTestId("first-try-green").textContent).toContain("67%");
  expect(screen.getByTestId("first-try-green").textContent).toContain("6 of 9 merged tasks");
  expect(screen.getByRole("heading", { name: "Muxxy Performance Over the Past 7 Days" })).toBeTruthy();
});

test("a time with nothing finished says so in each number", async () => {
  const none = { average: null, median: null, count: 0 };
  show(COSTS, "/performance", { ...NUMBERS, tasks: 0, merged: 0, cost_per_task: none, cost_per_pull_request: none, cost_per_goal: none, dollar_hours_per_completed_task: none });

  const key = await screen.findByTestId("dollar-hours");
  expect(key.textContent).toContain("none");
  expect(key.textContent).toContain("No merged tasks in this range");
});

test("Goal Cost Composition shows each stage's average share over the completed goals, with the goals folded under it", async () => {
  show(COSTS);
  const section = await screen.findByTestId("goal-costs");
  expect(section.textContent).toContain("Goal Cost Composition");
  // The ring and its legend were grey on production when the series colors were defined on one page only: the
  // console's stylesheet defines them for every page, in both themes.
  const node = (globalThis as unknown as { process: { getBuiltinModule: (id: string) => { readFileSync: (path: string, enc: string) => string } } }).process;
  const styles = node.getBuiltinModule("node:fs").readFileSync("src/styles.css", "utf8");
  expect(styles).toMatch(/:root \{[^}]*--series-1: #/);
  expect(styles).toMatch(/\[data-mantine-color-scheme="dark"\] \{[^}]*--series-1: #/);
  expect(screen.getByTestId("composition-over").textContent).toBe("The average over 1 completed goal in this range.");
  // The stages in the order the work goes through them, each with its share and its average dollars.
  const stages = [...screen.getByTestId("composition").children].map((row) => row.textContent);
  expect(stages).toEqual(["Planning10%$1.00", "Task runs60%$6.00", "Reviews20%$2.00", "Fixes10%$1.00", "Writing pass0%$0.00", "Narratives0%$0.00"]);
  // The goals one by one are folded away until asked for, their columns in the same order.
  const toggle = screen.getByTestId("goal-costs-toggle");
  expect(toggle.getAttribute("aria-expanded")).toBe("false");
  fireEvent.click(toggle);
  expect(toggle.getAttribute("aria-expanded")).toBe("true");
  const head = [...section.querySelectorAll("th")].map((th) => th.textContent);
  expect(head).toEqual(["Goal", "Total", "Planning", "Task runs", "Reviews", "Fixes", "Writing pass", "Narratives"]);
});

test("the shares count every goal the same, and only completed goals when there are any", () => {
  const goal = (total: number, parts: Record<string, number>, status = "met") => ({ goal_id: "g", title: "", status, total, parts });
  // A $100 goal that is all task runs and a $10 goal that is all planning: half and half, not 91% and 9%.
  const parts = composition([goal(100, { task: 100 }), goal(10, { planning: 10 })]);
  expect(parts.find((p) => p.stage === "task")).toEqual({ stage: "task", share: 0.5, usd: 50 });
  expect(parts.find((p) => p.stage === "planning")).toEqual({ stage: "planning", share: 0.5, usd: 5 });
  expect(composition([])[0].share).toBe(0);
});

test("at phone width the filters are hidden until Filters is pressed, then each one changes the page", async () => {
  vi.stubGlobal("matchMedia", (query: string) => ({ matches: query.includes("max-width"), media: query, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} }));
  const asked = show(COSTS, "/performance?model=claude-sonnet-5");
  const button = await screen.findByRole("button", { name: "Filters (1)" });
  expect(screen.queryByLabelText("Run type")).toBeNull();
  expect(screen.queryByLabelText("Model")).toBeNull();
  fireEvent.click(button);
  // Goal and repository have one choice each, so only Model and Run type are offered.
  const field = (label: string) => screen.getAllByLabelText(label).find((e) => e.tagName === "INPUT")!;
  for (const [label, option, param] of [["Model", "claude-opus-5-5", "model"], ["Run type", "Reviews", "kind"]]) {
    const before = asked.length;
    fireEvent.focus(field(label));
    fireEvent.click(field(label));
    await waitFor(() => expect(screen.getAllByRole("option", { hidden: true }).map((o) => o.textContent)).toContain(option));
    fireEvent.click(screen.getByRole("option", { name: option, hidden: true }));
    await waitFor(() => expect(asked.length).toBeGreaterThan(before));
    expect(asked[asked.length - 1]).toContain(`${param}=`);
  }
  expect(asked[asked.length - 1]).toContain("kind=review");
  expect(screen.getByRole("button", { name: "Filters (2)" })).toBeTruthy();
});

function showCloud(cloud: { configured: boolean; harvested_at?: string; error?: string | null; note: string }, total: number) {
  vi.stubGlobal("fetch", (url: string) => {
    const body = url === "/v1/outside" ? { down: [], checked_at: "" } : { ...COSTS, total, group_by: "kind", series: [], sources: { ...COSTS.sources, cloud } };
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  render(<MantineProvider theme={theme}><MemoryRouter><CostExplorer fixed="cloud" /></MemoryRouter></MantineProvider>);
}

test("a cloud bill that cannot be read says why in place of zeroed numbers", async () => {
  showCloud({ configured: true, error: "the dataset has no billing export table yet. Turn on the export in Google Cloud Billing", note: "The Google Cloud bill, by service." }, 0);
  expect((await screen.findByTestId("cost-unread")).textContent).toContain("no billing export table yet");
  expect(screen.queryByTestId("cost-stats")).toBeNull();
});

test("a cloud bill read before, whose last read failed, keeps its numbers", async () => {
  showCloud({ configured: true, harvested_at: "2026-11-23T10:00:00Z", error: "the billing query did not finish in time", note: "The Google Cloud bill, by service." }, 8.71);
  expect(await screen.findByTestId("cost-stats")).toBeTruthy();
  expect(screen.queryByTestId("cost-unread")).toBeNull();
});

test.each([
  ["the gateway answered 502 at the spend read; GatewayError: upstream reset", "The last read failed: Upstream reset."],
  ['{"error": {"code": 502, "message": "upstream reset"}}', "See the text as written."],
])("a cost source whose last read failed says why, or where the error as written is, with a button that opens it (%s)", async (error, reads) => {
  show({ ...COSTS, sources: { ...COSTS.sources, model: { configured: true, harvested_at: "2026-11-23T10:00:00Z", error, note: "What model calls cost, from each run's grant." } } });
  const sources = await screen.findByTestId("cost-sources");
  const line = await within(sources).findByText(/The last read failed:/);
  expect(line.textContent).toContain(reads);
  expect(line.textContent).not.toMatch(/failed:\s*$/);
  fireEvent.click(within(line).getByRole("button", { name: "See the text as written" }));
  expect((await screen.findByTestId("said-details")).textContent).toBe(error);
});

// Three days of AI costs with the server's hourly line: at each hour, what the 24 hours up to its end cost.
function withHourlyLine(): Costs {
  const hours = Array.from({ length: 72 }, (_, k) => new Date(Date.UTC(2026, 10, 9, k)).toISOString().replace(".000Z", "+00:00"));
  const spentAt = (k: number) => (k >= 36 ? 3.25 : 0) - (k >= 60 ? 3.25 : 0) + (k >= 60 ? 1.26 : 0);
  return {
    ...COSTS,
    group_by: "model",
    series: [{ key: "claude-sonnet-5", usd: [0, 3.25, 1.26], total: 4.51 }],
    totals: [0, 3.25, 1.26],
    hourly: { hours, series: [{ key: "claude-sonnet-5", usd: hours.map((_, k) => spentAt(k)) }], totals: hours.map((_, k) => spentAt(k)) },
  };
}

test("the Day view draws its areas through the hourly line, a point every hour", async () => {
  show(withHourlyLine(), "/performance?range=7");
  const chart = await screen.findByTestId("cost-chart");
  const band = chart.querySelector('path[data-series="claude-sonnet-5"]')!;
  // The top edge and the floor, one point per hour from the first day's middle on: well past a point per day.
  expect(band.getAttribute("d")!.split("L").length).toBeGreaterThan(100);
});

test("the Hourly view is offered for AI costs over 7 days at most", async () => {
  const asked = show(COSTS, "/performance?range=7");
  await screen.findByTestId("cost-stats");
  const hourly = screen.getByRole("radio", { name: "Hourly" }) as HTMLInputElement;
  expect(hourly.disabled).toBe(false);
  fireEvent.click(hourly);
  await waitFor(() => expect(asked[asked.length - 1]).toContain("bucket=hour"));

  // 30 days is past the Hour view: a link to it shows the costs per day, and the button is off.
  const longer = show(COSTS, "/performance?range=30&bucket=hour");
  await waitFor(() => expect(longer.length).toBeGreaterThan(0));
  expect(longer[0]).toContain("bucket=day");
  expect(screen.getAllByRole("radio", { name: "Hourly" }).some((r) => (r as HTMLInputElement).disabled)).toBe(true);
});

test("an hour's label says its day and its hour", () => {
  const label = bucketLabel("2026-11-10T15:00:00+00:00", "hour");
  expect(label).toMatch(/Nov 1[01]/);
  expect(label).toMatch(/(AM|PM)/);
});

test("the hour axis marks each local midnight with its day, and the hours between within two days", () => {
  const at = (h: number) => new Date(2026, 10, 10, h).toISOString();
  expect(hourMark(at(0), 72)).toBe("Nov 10");
  expect(hourMark(at(6), 72)).toBeNull();
  expect(hourMark(at(6), 48)).toBe("6 AM");
  expect(hourMark(at(7), 48)).toBeNull();
});

test("a legend chip hides its series in the chart and the list, and pressing it again shows it", async () => {
  show({ ...COSTS, group_by: "activity", series: [{ key: "coding", usd: [0, 3.25, 1.26], total: 4.51 }, { key: "", usd: [0, 4.2, 0], total: 4.2 }], labels: { coding: "Write code" } }, "/performance?by=activity");
  const legend = await screen.findByTestId("cost-legend");
  const coding = within(legend).getByRole("button", { name: "Write code" });
  expect(within(legend).getByRole("button", { name: "Other" })).toBeTruthy();
  expect(coding.getAttribute("aria-pressed")).toBe("true");
  expect(screen.getByTestId("cost-chart").querySelectorAll("path[data-series]").length).toBe(2);

  fireEvent.click(coding);
  await waitFor(() => expect(screen.getByTestId("cost-chart").querySelectorAll("path[data-series]").length).toBe(1));
  expect(screen.getByTestId("cost-chart").querySelector('path[data-series="coding"]')).toBeNull();
  expect(within(screen.getByTestId("cost-legend")).getByRole("button", { name: "Write code" }).getAttribute("aria-pressed")).toBe("false");
  const list = screen.getByTestId("cost-breakdown");
  expect(list.textContent).not.toContain("Write code");
  expect(list.textContent).toContain("Other$4.20 100%");
  expect(screen.getByTestId("cost-breakdown-total").textContent).toBe("Total$4.20");

  fireEvent.click(within(screen.getByTestId("cost-legend")).getByRole("button", { name: "Write code" }));
  await waitFor(() => expect(screen.getByTestId("cost-chart").querySelectorAll("path[data-series]").length).toBe(2));
  expect(screen.getByTestId("cost-breakdown").textContent).toContain("Write code$4.51");
});

test("one control shows every hidden series again, and the chips come from the link", async () => {
  show({ ...COSTS, group_by: "activity", series: [{ key: "coding", usd: [0, 3.25, 1.26], total: 4.51 }, { key: "", usd: [0, 4.2, 0], total: 4.2 }], labels: { coding: "Write code" } }, "/performance?by=activity&hide=coding,-");
  const legend = await screen.findByTestId("cost-legend");
  expect(within(legend).getByRole("button", { name: "Write code" }).getAttribute("aria-pressed")).toBe("false");
  fireEvent.click(within(legend).getByRole("button", { name: "Show all" }));
  await waitFor(() => expect(screen.getByTestId("cost-chart").querySelectorAll("path[data-series]").length).toBe(2));
  expect((within(screen.getByTestId("cost-legend")).getByRole("button", { name: "Show all" }) as HTMLButtonElement).disabled).toBe(true);
});

test("the chip for a series with no key hides it and shows it again", async () => {
  show({ ...COSTS, group_by: "activity", series: [{ key: "coding", usd: [0, 3.25, 1.26], total: 4.51 }, { key: "", usd: [0, 4.2, 0], total: 4.2 }], labels: { coding: "Write code" } }, "/performance?by=activity");
  const legend = await screen.findByTestId("cost-legend");
  fireEvent.click(within(legend).getByRole("button", { name: "Other" }));
  await waitFor(() => expect(screen.getByTestId("cost-chart").querySelectorAll("path[data-series]").length).toBe(1));
  expect(screen.getByTestId("cost-breakdown").textContent).not.toContain("Other");
  expect(within(screen.getByTestId("cost-legend")).getByRole("button", { name: "Other" }).getAttribute("aria-pressed")).toBe("false");
  fireEvent.click(within(screen.getByTestId("cost-legend")).getByRole("button", { name: "Other" }));
  await waitFor(() => expect(screen.getByTestId("cost-chart").querySelectorAll("path[data-series]").length).toBe(2));
});

test("the cost per active user tile says when no one worked on a goal, and explains itself", async () => {
  show({ ...COSTS, active_users: 0, user_days: 0, per_active_user: null });
  const stats = await screen.findByTestId("cost-stats");
  expect(stats.textContent).toContain("Cost per active user per day–No one worked on a goal in these days");
  fireEvent.mouseEnter(within(stats).getByRole("button", { name: "About Cost per active user per day" }));
  expect(await screen.findByText(/The total divided by the days each user worked on a goal\. A user worked/)).toBeTruthy();
});

test("the title and the Goal Cost Composition heading name the days, and the title names the filters", async () => {
  show(COSTS, "/performance?range=90&kind=review&outcome=merged&model=a,b,c");
  expect(await screen.findByRole("heading", { level: 1, name: "Muxxy Performance Over the Past 90 Days (Model: 3 chosen; Run type: Reviews; 1 more filter)" })).toBeTruthy();
  expect((await screen.findByTestId("goal-costs")).textContent).toContain("Goal Cost Composition Over the Past 90 Days");
  expect(screen.getByTestId("goal-costs").textContent).not.toContain("Run type");
  expect(screen.getByTestId("filters-note").textContent).toContain("The filters change only the costs further down.");
});

test("a custom range names its dates, one day names the day, and no filter shows no note", async () => {
  show(COSTS, "/performance?range=custom&from=2026-12-20&to=2026-12-20");
  expect(await screen.findByRole("heading", { level: 1, name: "Muxxy Performance on Dec 20, 2026" })).toBeTruthy();
  expect(screen.queryByTestId("filters-note")).toBeNull();
});

test("a custom range of several days says from and to", async () => {
  show(COSTS, "/performance?range=custom&from=2026-12-01&to=2026-12-20");
  expect(await screen.findByRole("heading", { level: 1, name: "Muxxy Performance From Dec 1, 2026 to Dec 20, 2026" })).toBeTruthy();
});
