import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import type { Costs, HarnessCompare } from "../../api";
import { forget } from "../../data";
import { theme } from "../../theme";
import { CloudPage } from "./AdminPages";
import { CostsPage } from "./CostsPage";

afterEach(() => {
  vi.unstubAllGlobals();
  forget();
  window.localStorage.clear();
});

const CLOUD_READ = { configured: true, harvested_at: "2026-11-23T10:00:00Z", note: "The Google Cloud bill, by service." };

const ALL: Costs = {
  from: "2026-11-09", to: "2026-11-11", bucket: "day", group_by: "source",
  buckets: ["2026-11-09", "2026-11-10", "2026-11-11"],
  series: [{ key: "model", usd: [0, 3.25, 1.26], total: 4.51 }, { key: "cloud", usd: [0, 4.2, 0], total: 4.2 }],
  totals: [0, 7.45, 1.26],
  trend: { slope: 0.63, start: 2.27, end: 3.53 },
  total: 8.71, daily_average: 2.9033, previous_total: 4, change_percent: 117.8, projected_month: 105.9, delivered: 1, per_delivered: 8.71,
  active_users: 2, user_days: 3, per_active_user: 2.9,
  top_tasks: [{ task_id: "t-1", title: "Fix it", usd: 3.25 }],
  labels: {},
  choices: { source: ["cloud", "model"], kind: ["planning", "task"], goal: ["g-a"], repo: ["o/r"], model: ["claude-sonnet-5"], operator: ["dave@example.com", "pat@example.com"] },
  sources: {
    model: { configured: true, note: "What model calls cost, from each run's grant." },
    cloud: CLOUD_READ,
  },
  scope: "all",
};

const HARNESSES: HarnessCompare = {
  from: "2026-11-09", to: "2026-11-10", asked_to: "2026-11-11",
  days: ["2026-11-09", "2026-11-10"],
  muxxy: { daily: [0, 17], total: 17, ai: 12, cloud: 5 },
  users: 2,
  harnesses: [
    { name: "Claude Code", plan: "Claude Enterprise", model: "claude-opus-5-5", seats: 20, seat_month_usd: "20.00", daily: [13.15, 36.5], total: 49.65, more: 1.9206 },
    { name: "Codex", plan: "ChatGPT Enterprise", model: "gpt-6.1-sol", seats: 2, seat_month_usd: "20.00", daily: [1.32, 18.18], total: 19.5, more: 0.1471 },
    { name: "Gemini CLI", plan: "Gemini Code Assist Enterprise", model: "gemini-3.1-pro-preview", seats: 2, seat_month_usd: "45.00", daily: [2.96, 12.04], total: 15, more: -0.1176 },
  ],
  cloud_connected: true,
};

// The console's users, as GET /v1/admin/users lists them: Sam has spent nothing yet, and Lee was removed.
const USERS = [
  { email: "dave@example.com", role: "admin", status: "active", invited_by: "", first_name: "Dave", invited_at: "2026-11-01T00:00:00Z", last_sign_in_at: null },
  { email: "pat@example.com", role: "user", status: "active", invited_by: "dave@example.com", first_name: null, invited_at: "2026-11-02T00:00:00Z", last_sign_in_at: null },
  { email: "sam@example.com", role: "user", status: "invited", invited_by: "dave@example.com", first_name: null, invited_at: "2026-11-03T00:00:00Z", last_sign_in_at: null },
  { email: "lee@example.com", role: "user", status: "deprovisioned", invited_by: "dave@example.com", first_name: "Lee", invited_at: "2026-11-04T00:00:00Z", last_sign_in_at: null },
];

// asked: the cost reads the page made, in order. The comparison's reads are answered apart and listed in compared.
let compared: string[] = [];
function show(costs: (url: string) => Costs, path = "/sysadmin/costs", harnesses: HarnessCompare | ((url: string) => HarnessCompare) = HARNESSES) {
  const asked: string[] = [];
  compared = [];
  vi.stubGlobal("fetch", (url: string) => {
    if (url === "/v1/outside") return Promise.resolve(new Response(JSON.stringify({ down: [], checked_at: "" }), { status: 200, headers: { "Content-Type": "application/json" } }));
    if (url === "/v1/admin/users") return Promise.resolve(new Response(JSON.stringify({ users: USERS }), { status: 200, headers: { "Content-Type": "application/json" } }));
    if (url.startsWith("/v1/costs/harnesses")) {
      compared.push(url);
      const found = typeof harnesses === "function" ? harnesses(url) : harnesses;
      return Promise.resolve(new Response(JSON.stringify(found), { status: 200, headers: { "Content-Type": "application/json" } }));
    }
    asked.push(url);
    return Promise.resolve(new Response(JSON.stringify(costs(url)), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  render(<MantineProvider theme={theme}><MemoryRouter initialEntries={[path]}><CostsPage /></MemoryRouter></MantineProvider>);
  return asked;
}

test("the Costs page opens on AI, and compares Muxxy's AI alone with the other harnesses", async () => {
  // Asked for AI alone, the comparison runs to the day asked for and Muxxy's figure leaves the cloud bill out.
  const ai: HarnessCompare = { ...HARNESSES, to: "2026-11-11", days: ["2026-11-09", "2026-11-10", "2026-11-11"], muxxy: { daily: [0, 12, 0], total: 12, ai: 12, cloud: 0 }, harnesses: HARNESSES.harnesses.map((h) => ({ ...h, daily: [...h.daily, 0] })) };
  const asked = show(() => ALL, "/sysadmin/costs", (url) => (url.includes("source=model") ? ai : HARNESSES));
  const stats = await screen.findByTestId("harness-stats");
  expect(asked[0]).toContain("source=model");
  expect(compared[0]).toContain("source=model");
  expect(stats.children[0].textContent).toBe("Muxxy$12.00AI calls only");
  expect(screen.getByText("Running total, Nov 9 to Nov 11")).toBeTruthy();

  // All adds the cloud bill to Muxxy's figure, to the bill's last full day.
  fireEvent.click(screen.getByRole("radio", { name: "All" }));
  await waitFor(() => expect(screen.getByTestId("harness-stats").children[0].textContent).toBe("Muxxy$17.00AI $12.00 and Google Cloud $5.00"));
  expect(compared[compared.length - 1]).not.toContain("source=");
  expect(asked[asked.length - 1]).not.toContain("source=");

  // Cloud has no comparison: the other harnesses' costs are AI costs.
  fireEvent.click(screen.getByRole("radio", { name: "Cloud" }));
  await waitFor(() => expect(screen.queryByTestId("harness-compare")).toBeNull());
});

test("a comparison that cannot be read for a new pick says why in its place", async () => {
  const json = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
  vi.stubGlobal("fetch", (url: string) => {
    if (url === "/v1/outside") return json({ down: [], checked_at: "" });
    if (url === "/v1/admin/users") return json({ users: USERS });
    if (url.startsWith("/v1/costs/harnesses")) return url.includes("source=model") ? json(HARNESSES) : json({ detail: "The comparison could not be read." }, 400);
    return json(ALL);
  });
  render(<MantineProvider theme={theme}><MemoryRouter initialEntries={["/sysadmin/costs"]}><CostsPage /></MemoryRouter></MantineProvider>);
  await screen.findByTestId("harness-stats");
  fireEvent.click(screen.getByRole("radio", { name: "All" }));
  expect(await screen.findByText("The comparison could not be read.")).toBeTruthy();
  // The AI-only answer kept from the last pick is not drawn as All's.
  expect(screen.queryByTestId("harness-compare")).toBeNull();
});

test("All shows every cost, AI and the cloud bill, split by cost category", async () => {
  const asked = show(() => ALL, "/sysadmin/costs?category=all");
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

test("Cloud breaks the bill down by service", async () => {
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
});

test("the sysadmin picks registered users, and every figure is their AI cost, under a title that names them", async () => {
  const asked = show(() => ALL, "/sysadmin/costs?category=cloud");
  await screen.findByTestId("cost-breakdown");
  const picker = await waitFor(() => screen.getAllByLabelText("Users").find((e) => e.tagName === "INPUT")!);
  expect((picker as HTMLInputElement).placeholder).toBe("All users");
  fireEvent.focus(picker);
  fireEvent.click(picker);
  // Every registered user, one who has spent nothing included, with the removed ones last.
  const listed = () => within(document.getElementById(picker.getAttribute("aria-controls")!)!).getAllByRole("option", { hidden: true });
  await waitFor(() =>
    expect(listed().map((o) => o.textContent)).toEqual([
      "Dave (dave@example.com)",
      "pat@example.com",
      "sam@example.com",
      "Sysadmin",
      "Muxxy",
      "Lee (lee@example.com)",
    ]),
  );
  fireEvent.click(screen.getByRole("option", { name: "sam@example.com", hidden: true }));
  await waitFor(() => expect(asked[asked.length - 1]).toContain("operator=sam%40example.com"));
  // The cloud bill belongs to no user: a picked user's costs are AI costs.
  expect(asked[asked.length - 1]).toContain("source=model");
  expect((screen.getByRole("radio", { name: "Cloud" }) as HTMLInputElement).disabled).toBe(true);
  expect((screen.getByRole("radio", { name: "All" }) as HTMLInputElement).disabled).toBe(true);
  await waitFor(() => expect(screen.getByText("AI cost per day, by model, for sam@example.com")).toBeTruthy());

  fireEvent.click(picker);
  fireEvent.click(await screen.findByRole("option", { name: "Dave (dave@example.com)", hidden: true }));
  await waitFor(() => expect(asked[asked.length - 1]).toContain("operator=sam%40example.com%2Cdave%40example.com"));
  await waitFor(() => expect(screen.getByText("AI cost per day, by model, for sam@example.com and Dave")).toBeTruthy());

  // The sysadmin's work and Muxxy's own are picked beside the users, and named in the title.
  fireEvent.click(picker);
  fireEvent.click(await screen.findByRole("option", { name: "Muxxy", hidden: true }));
  await waitFor(() => expect(asked[asked.length - 1]).toContain("%2Cmuxxy"));
  await waitFor(() => expect(screen.getByText("AI cost per day, by model, for sam@example.com, Dave and Muxxy")).toBeTruthy());
});

test("with no user picked the title says all users", async () => {
  show(() => ALL, "/sysadmin/costs?category=ai");
  await screen.findByTestId("cost-breakdown");
  await waitFor(() => expect(screen.getByText(/AI cost per day, by .*, for all users/)).toBeTruthy());
});

test("a picked user is kept in the URL, and an email no longer registered is marked", async () => {
  const asked = show(() => ALL, "/sysadmin/costs?user=gone%40example.com");
  await screen.findByTestId("cost-breakdown");
  expect(asked[0]).toContain("operator=gone%40example.com");
  await waitFor(() => expect(screen.getByText("Not a user now: gone@example.com")).toBeTruthy());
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
  show(() => ({ ...ALL, total: 4.51, series: [ALL.series[0]], sources: { ...ALL.sources, cloud: { configured: true, error: "BigQuery answered 403: access denied", note: "The Google Cloud bill, by service." } } }), "/sysadmin/costs?category=all");
  const unread = await screen.findByTestId("cost-unread");
  expect(within(unread).getByText("These totals leave out the Google Cloud bill")).toBeTruthy();
  expect(unread.textContent).toContain("access denied");
  expect(screen.getByTestId("cost-stats").textContent).toContain("$4.51");
});

test("the Google Cloud page links to each server and the console and shows no costs", async () => {
  vi.stubGlobal("fetch", (url: string) => {
    const servers = [{ name: "mh-server-2", said: "Server 2" }];
    const body = url.startsWith("/v1/admin/cloud") ? { project: "p-1", region: "us-central1", zone: "us-central1-a", servers } : {
      provider_setup: {
        google: { configured: false, setting: "GOOGLE_GEMINI_API_KEY" },
        openai: { configured: true, setting: "OPENAI_API_KEY" },
        bedrock: { configured: false, setting: null },
      },
    };
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  render(<MantineProvider theme={theme}><MemoryRouter><CloudPage /></MemoryRouter></MantineProvider>);
  const linked = (title: string) => screen.getByText(title).closest("a")?.getAttribute("href");
  expect(await screen.findByText("The main server")).toBeTruthy();
  expect(linked("The main server")).toContain("/zones/us-central1-a/instances/mh-vm?project=p-1");
  expect(linked("Server 2")).toContain("/zones/us-central1-a/instances/mh-server-2?project=p-1");
  expect((await screen.findByText("Model providers")).closest("section")?.id).toBe("model-providers");
  expect(linked("GOOGLE_GEMINI_API_KEY")).toContain("/secret/GOOGLE_GEMINI_API_KEY/versions?project=p-1");
  expect(screen.getByText("Not configured")).toBeTruthy();
  expect(screen.getByText("Key set")).toBeTruthy();
  expect(screen.queryByText("Amazon Bedrock")).toBeNull();
  expect(screen.queryByText("Cloud costs")).toBeNull();
  expect(screen.queryByTestId("cost-stats")).toBeNull();
});

// The comparison starts folded: a test of what it shows starts from a person who opened it before.
function openCompare() {
  window.localStorage.setItem("mh:fold:/sysadmin/costs:costs-harnesses", "open");
}

test("under All, the Costs page says how much more the same work costs on each other coding harness, to the last day of the cloud bill", async () => {
  openCompare();
  show(() => ALL, "/sysadmin/costs?category=all");
  const stats = await screen.findByTestId("harness-stats");
  expect([...stats.children].map((tile) => tile.textContent)).toEqual([
    "Muxxy$17.00AI $12.00 and Google Cloud $5.00",
    "Claude Code192% more$49.65 for the same work",
    "Codex15% more$19.50 for the same work",
    "Gemini CLI12% less$15.00 for the same work",
  ]);
  expect(screen.getByRole("button", { name: "About Claude Code" })).toBeTruthy();
  expect(screen.getByText(/Running total, Nov 9 to Nov 10, the last full day of the Google Cloud bill/)).toBeTruthy();
  const chart = screen.getByTestId("harness-chart");
  expect([...chart.querySelectorAll("[data-line]")].map((l) => l.getAttribute("data-line"))).toEqual(["Muxxy", "Claude Code", "Codex", "Gemini CLI"]);
  expect(chart.querySelector('[data-line="Muxxy"]')?.getAttribute("stroke")).toBe("var(--series-1)");
  expect(screen.getByRole("link", { name: "Change the harnesses" }).getAttribute("href")).toBe("/config?kind=other_harnesses");
});

test("unticking a harness takes it off the chart and its figure away, and the others keep their colors", async () => {
  openCompare();
  show(() => ALL);
  await screen.findByTestId("harness-chart");
  const gemini = () => screen.getByTestId("harness-chart").querySelector('[data-line="Gemini CLI"]')?.getAttribute("stroke");
  expect(gemini()).toBe("var(--series-4)");
  fireEvent.click(screen.getByRole("checkbox", { name: "Codex" }));
  await waitFor(() => expect(screen.getByTestId("harness-stats").textContent).not.toContain("Codex"));
  const lines = [...screen.getByTestId("harness-chart").querySelectorAll("[data-line]")].map((l) => l.getAttribute("data-line"));
  expect(lines).toEqual(["Muxxy", "Claude Code", "Gemini CLI"]);
  expect(gemini()).toBe("var(--series-4)");
});

test("both cost charts draw a line at each change of the VM's size, named by the new size", async () => {
  const mark = {
    at: "2026-11-10T17:37:49+00:00", machine_type: "n2-standard-48", slots: 14, label: "n2-standard-48, 14 task sandboxes",
    change: "e2-standard-32, 12 task sandboxes to n2-standard-48, 14 task sandboxes",
  };
  const later = { ...mark, at: "2026-11-20T00:00:00+00:00", machine_type: "e2-highmem-16", label: "e2-highmem-16, 12 task sandboxes" };
  show(() => ({ ...ALL, marks: [mark, later] }), "/sysadmin/costs", { ...HARNESSES, marks: [mark] });
  const drawn = (await screen.findByTestId("cost-chart")).querySelectorAll("[data-mark]");
  expect([...drawn].map((m) => m.getAttribute("data-mark"))).toEqual(["n2-standard-48"]);
  expect(drawn[0].textContent).toContain("n2-standard-48, 14 task sandboxes");
  expect(drawn[0].getAttribute("aria-label")).toContain(": e2-standard-32, 12 task sandboxes to n2-standard-48, 14 task sandboxes");
  const running = (await screen.findByTestId("harness-chart")).querySelectorAll("[data-mark]");
  expect([...running].map((m) => m.getAttribute("data-mark"))).toEqual(["n2-standard-48"]);
});

test("days the cloud bill does not cover yet show no comparison", async () => {
  show(() => ALL, "/sysadmin/costs?category=all", { ...HARNESSES, days: [], harnesses: [], muxxy: { daily: [], total: 0, ai: 0, cloud: 0 } });
  expect(await screen.findByText("The Google Cloud bill does not cover these days yet.")).toBeTruthy();
  expect(screen.queryByTestId("harness-chart")).toBeNull();
});

test("every figure on the Costs page says what it means, cost per delivered task among them", async () => {
  show(() => ALL);
  const stats = await screen.findByTestId("cost-stats");
  expect(stats.textContent).toContain("Cost per delivered task$8.711 task merged");
  expect(stats.textContent).toContain("Cost per active user per day$2.902 users worked on goals");
  for (const tile of stats.children) expect(within(tile as HTMLElement).getAllByRole("button", { name: /^About / })).toHaveLength(1);
});

test("the comparison is the last section on the page, starts folded, and stays open once opened", async () => {
  show(() => ALL);
  const compare = await screen.findByTestId("harness-compare");
  const sources = await screen.findByTestId("cost-sources");
  expect(sources.compareDocumentPosition(compare) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  const title = within(compare).getByRole("button", { name: "Muxxy against other coding harnesses" });
  expect(title.getAttribute("aria-expanded")).toBe("false");
  fireEvent.click(title);
  expect(title.getAttribute("aria-expanded")).toBe("true");
  expect(window.localStorage.getItem("mh:fold:/sysadmin/costs:costs-harnesses")).toBe("open");
  cleanup();
  show(() => ALL);
  const again = await screen.findByTestId("harness-compare");
  expect(within(again).getByRole("button", { name: "Muxxy against other coding harnesses" }).getAttribute("aria-expanded")).toBe("true");
});

test("a section folds away under its title, and stays folded the next time the page opens", async () => {
  show(() => ALL);
  await screen.findByTestId("cost-breakdown");
  const title = screen.getByRole("button", { name: "Where the money went" });
  expect(title.getAttribute("aria-expanded")).toBe("true");
  fireEvent.click(title);
  expect(title.getAttribute("aria-expanded")).toBe("false");
  expect(window.localStorage.getItem("mh:fold:/sysadmin/costs:cost-breakdown")).toBe("closed");
});

test("the cost per active user tile says when no one worked on a goal", async () => {
  show(() => ({ ...ALL, active_users: 0, user_days: 0, per_active_user: null }));
  const stats = await screen.findByTestId("cost-stats");
  expect(stats.textContent).toContain("Cost per active user per day–No one worked on a goal in these days");
});
