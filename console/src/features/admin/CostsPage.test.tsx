import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import type { CostCompare, Costs } from "../../api";
import { theme } from "../../theme";
import { CloudPage } from "./AdminPages";
import { CostsPage } from "./CostsPage";

afterEach(() => vi.unstubAllGlobals());

const CLOUD_READ = { configured: true, harvested_at: "2026-11-23T10:00:00Z", note: "The Google Cloud bill, by service." };

const ALL: Costs = {
  from: "2026-11-09", to: "2026-11-11", bucket: "day", group_by: "source",
  buckets: ["2026-11-09", "2026-11-10", "2026-11-11"],
  series: [{ key: "model", usd: [0, 3.25, 1.26], total: 4.51 }, { key: "cloud", usd: [0, 4.2, 0], total: 4.2 }],
  totals: [0, 7.45, 1.26],
  trend: { slope: 0.63, start: 2.27, end: 3.53 },
  total: 8.71, daily_average: 2.9033, previous_total: 4, change_percent: 117.8, projected_month: 105.9,
  top_tasks: [{ task_id: "t-1", title: "Fix it", usd: 3.25 }],
  labels: {},
  choices: { source: ["cloud", "model"], kind: ["planning", "task"], goal: ["g-a"], repo: ["o/r"], model: ["claude-sonnet-5"], operator: ["dave@example.com", "pat@example.com"] },
  sources: {
    model: { configured: true, note: "What model calls cost, from each run's grant." },
    cloud: CLOUD_READ,
  },
  scope: "all",
};

const COMPARE: CostCompare = {
  from: "2026-11-09", to: "2026-11-11", days: 3,
  muxxy: { ai: 12, cloud: 5, total: 17 },
  managed_agents: { ai: 16.08, hours: 2, sessions: 0.16, total: 16.24 },
  enterprise: { ai: 16.08, users: 2, seats: 20, seat_cost: 39.45, total: 55.53 },
  other_models: { paid: 0.4, as_claude: 4.48 },
  prices: { session_hour_usd: "0.08", seat_month_usd: "20.00", min_seats: 20 },
  cloud_connected: true,
};

// asked: the cost reads the page made, in order. The comparison's read is answered apart and not listed.
function show(costs: (url: string) => Costs, path = "/sysadmin/costs") {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    if (url === "/v1/outside") return Promise.resolve(new Response(JSON.stringify({ down: [], checked_at: "" }), { status: 200, headers: { "Content-Type": "application/json" } }));
    if (url.startsWith("/v1/costs/compare")) return Promise.resolve(new Response(JSON.stringify(COMPARE), { status: 200, headers: { "Content-Type": "application/json" } }));
    asked.push(url);
    return Promise.resolve(new Response(JSON.stringify(costs(url)), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  render(<MantineProvider theme={theme}><MemoryRouter initialEntries={[path]}><CostsPage /></MemoryRouter></MantineProvider>);
  return asked;
}

test("the Costs page opens on every cost, AI and the cloud bill, split by cost category", async () => {
  const asked = show(() => ALL);
  const breakdown = await screen.findByTestId("cost-breakdown");
  expect(asked[0]).toContain("group_by=source");
  expect(asked[0]).not.toContain("source=");
  expect(breakdown.textContent).toContain("AI$4.51");
  expect(breakdown.textContent).toContain("Cloud$4.20");
  expect(screen.getByText("Cost per day, by cost category")).toBeTruthy();
  // Where the figures come from: both sources, since both are in the totals.
  const sources = screen.getByTestId("cost-sources").textContent ?? "";
  expect(sources).toContain("What model calls cost");
  expect(sources).toContain("The Google Cloud bill");
});

test("Cloud breaks the bill down by service, and AI offers every user as a filter", async () => {
  const asked = show((url) =>
    url.includes("source=cloud")
      ? { ...ALL, group_by: "kind", total: 4.2, series: [{ key: "Compute Engine", usd: [0, 4, 0], total: 4 }, { key: "Cloud Run", usd: [0, 0.2, 0], total: 0.2 }] }
      : url.includes("source=model")
        ? { ...ALL, group_by: "model", total: 4.51, series: [{ key: "claude-sonnet-5", usd: [0, 3.25, 1.26], total: 4.51 }] }
        : ALL,
  );
  await screen.findByTestId("cost-breakdown");
  fireEvent.click(screen.getByRole("radio", { name: "Cloud" }));
  await waitFor(() => expect(asked[asked.length - 1]).toContain("source=cloud"));
  expect(asked[asked.length - 1]).toContain("group_by=kind");
  await waitFor(() => expect(screen.getByTestId("cost-breakdown").textContent).toContain("Compute Engine$4.00"));
  expect(screen.getByText("Cloud cost per day, by cloud service")).toBeTruthy();

  fireEvent.click(screen.getByRole("radio", { name: "AI" }));
  await waitFor(() => expect(asked[asked.length - 1]).toContain("source=model"));
  await waitFor(() => expect(screen.getAllByLabelText("User").some((e) => e.tagName === "INPUT")).toBe(true));
  const user = screen.getAllByLabelText("User").find((e) => e.tagName === "INPUT")!;
  fireEvent.focus(user);
  fireEvent.click(user);
  await waitFor(() => expect(screen.getAllByRole("option", { hidden: true }).map((o) => o.textContent)).toContain("pat@example.com"));
  fireEvent.click(screen.getByRole("option", { name: "pat@example.com", hidden: true }));
  await waitFor(() => expect(asked[asked.length - 1]).toContain("operator=pat%40example.com"));
});

test("a change of category clears the breakdown and filters of the one left", async () => {
  const asked = show(() => ALL, "/sysadmin/costs?category=ai&model=claude-sonnet-5&by=goal");
  await screen.findByTestId("cost-breakdown");
  expect(asked[0]).toContain("model=claude-sonnet-5");
  expect(asked[0]).toContain("group_by=goal");
  fireEvent.click(screen.getByRole("radio", { name: "All" }));
  await waitFor(() => expect(asked[asked.length - 1]).toContain("group_by=source"));
  // Back to AI: the model filter and the goal breakdown are gone, so AI opens on its first breakdown.
  fireEvent.click(screen.getByRole("radio", { name: "AI" }));
  await waitFor(() => expect(asked[asked.length - 1]).toContain("source=model"));
  expect(asked[asked.length - 1]).not.toContain("model=claude-sonnet-5");
  expect(asked[asked.length - 1]).toContain("group_by=model");
});

test("under All, a cloud bill that cannot be read is said above totals that leave it out", async () => {
  show(() => ({ ...ALL, total: 4.51, series: [ALL.series[0]], sources: { ...ALL.sources, cloud: { configured: true, error: "BigQuery answered 403: access denied", note: "The Google Cloud bill, by service." } } }));
  const unread = await screen.findByTestId("cost-unread");
  expect(within(unread).getByText("These totals leave out the Google Cloud bill")).toBeTruthy();
  expect(unread.textContent).toContain("access denied");
  expect(screen.getByTestId("cost-stats").textContent).toContain("$4.51");
});

test("the Google Cloud page links to the console and shows no costs", async () => {
  vi.stubGlobal("fetch", (url: string) => {
    const body = url.startsWith("/v1/admin/deploys") ? { version: "1.0.0", commit: null, revision: null, project: "p-1", region: "us-central1", zone: "us-central1-a" } : {};
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  render(<MantineProvider theme={theme}><MemoryRouter><CloudPage /></MemoryRouter></MantineProvider>);
  expect(await screen.findByText("The VM")).toBeTruthy();
  expect(screen.queryByText("Cloud costs")).toBeNull();
  expect(screen.queryByTestId("cost-stats")).toBeNull();
});

test("the Costs page compares Muxxy's total with Claude Managed Agents and Claude Enterprise for the range", async () => {
  show(() => ALL);
  const rows = await screen.findAllByTestId("compare-row");
  expect(screen.getByRole("button", { name: "What Claude Enterprise is" })).toBeTruthy();
  expect(rows.map((r) => r.textContent)).toEqual([
    "Muxxy$12.00$5.00 for Google Cloud$17.00",
    "Claude Managed Agents$16.08$0.16 for 2.0 hours of runs$16.24$0.76 less",
    "Claude Enterprise$16.08$39.45 for 20 seats$55.53$38.53 more",
  ]);
  expect(screen.getByText(/Runs on other labs' models cost \$0\.40\. Claude would charge \$4\.48/)).toBeTruthy();
  expect(screen.getByRole("link", { name: "Change the prices" }).getAttribute("href")).toBe("/config?kind=compare_prices");
});
