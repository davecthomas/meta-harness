// Created by the meta-harness in run t-36100aebb33f:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { changed, PAST_DUE_MS } from "../../data";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { retries } from "../../client";
import { Announcer } from "../../components/Announcer";
import { saysOnce } from "../../saysOnce";
import { fakeTime, pass } from "../../testClock";
import { theme } from "../../theme";
import { StartAfter } from "../goals/StartAfter";
import { Overview, TodaySpend } from "./Overview";
import { forgetNeeds } from "./needsYou";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
const SAYS = "The plan is ready, with 3 new tasks. None of its tasks start until you approve it.";

beforeEach(() => { window.localStorage.clear(); retries.baseMs = 0; });
afterEach(() => { vi.unstubAllGlobals(); retries.baseMs = 400; forgetNeeds(); });

function served(text: string, raw: string, raw_by: string) {
  const wordings = Object.fromEntries(["casual", "balanced", "formal"].flatMap((t) => ["low", "medium", "high"].map((d) => [`${t}.${d}`, text])));
  return { text, raw, raw_by, kind: null, wordings, until: null, refs: [] };
}

function draw(more: Record<string, unknown> = {}) {
  const need = {
    key: "approve_plan:g-1", action: "approve_plan", ref: "", task_id: "", pr_url: "", asks: "Approve the plan", title: "", since: "",
    goal_id: "g-1", goal: "Add exports", label: "", what: SAYS, said: served(SAYS, SAYS, "muxxy"), ...more,
  };
  vi.stubGlobal("fetch", (url: string) => {
    if (url.startsWith("/v1/needs")) return Promise.resolve(json({ needs: [need], count: 1 }));
    if (url.startsWith("/v1/overview/activity")) return Promise.resolve(json({ items: [], more: false }));
    if (url.startsWith("/v1/supervisor")) return Promise.resolve(json({ every_seconds: 60, last_pass: null }));
    if (url.startsWith("/v1/goals") || url.startsWith("/v1/tasks")) return Promise.resolve(json({ goals: [], tasks: [], total: 0 }));
    return Promise.resolve(json({ detail: "not here" }, 404));
  });
  render(<MantineProvider theme={theme}><MemoryRouter><Overview /></MemoryRouter></MantineProvider>);
}

test("a need whose detail repeats its sentence shows the fact once, with no Details control", async () => {
  draw();
  const row = await screen.findByTestId("needs-you-approve_plan:g-1");
  expect(row.textContent).toContain(SAYS);
  expect(row.querySelector("[data-testid=said-details]")).toBeNull();
  saysOnce(row);
  saysOnce(screen.getByTestId("needs-you-list"));
});

test("a resolved approval leaves Needs you but remains in the history", async () => {
  let needs = [{ key: "approve_plan:g-1", action: "approve_plan", asks: "Approve the plan", goal_id: "g-1", goal: "Exports", what: SAYS }];
  vi.stubGlobal("fetch", async (url: string) => {
    if (url === "/v1/needs") return json({ needs });
    if (url.startsWith("/v1/overview/activity")) return json({ items: [{ id: "a", at: new Date().toISOString(), line: ["Approval requested."], context: [] }] });
    if (url.startsWith("/v1/goals?")) return json({ goals: [], total: 0 });
    return json({}, 404);
  });
  render(<MantineProvider theme={theme}><MemoryRouter><Overview /></MemoryRouter></MantineProvider>);
  await screen.findByTestId("needs-you-approve_plan:g-1");
  needs = [];
  await act(() => changed({ kinds: ["needs"] }));
  expect(await screen.findByText("All good here.")).toBeTruthy();
  expect(screen.queryByTestId("needs-you-list")).toBeNull();
  expect(screen.getByText("Approval requested.")).toBeTruthy();
});

test("a watching goal its month's budget stopped offers Raise budget and Stop watching on its row", async () => {
  const says = "The goal has spent its budget of $10 for this month, so its work has stopped.";
  draw({ key: "raise_or_stop_watching:g-1", action: "raise_or_stop_watching", asks: "Raise the budget or stop watching", what: says, said: served(says, says, "muxxy") });
  const row = await screen.findByTestId("needs-you-goal-g-1");
  expect(within(row).getByRole("button", { name: "Raise budget" })).toBeTruthy();
  expect(within(row).getByRole("button", { name: "Stop watching" })).toBeTruthy();
});

test("Overview shares open goals with Start after and the live region, without asking for a report or narrative", async () => {
  const asked: string[] = [];
  const open = [
    { id: "g-1", title: "Export", statement: "", repos: ["o/a"], status: "active" },
    { id: "g-2", title: "Docs", statement: "", repos: ["o/b"], status: "paused" },
  ];
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    if (url.startsWith("/v1/needs")) return Promise.resolve(json({ needs: [], count: 0 }));
    if (url.startsWith("/v1/overview/activity")) return Promise.resolve(json({ items: [], more: false }));
    if (url.startsWith("/v1/supervisor")) return Promise.resolve(json({ every_seconds: 60, last_pass: null }));
    if (url.startsWith("/v1/goals?status=")) return Promise.resolve(json({ goals: open, total: open.length }));
    if (url.startsWith("/v1/goals") || url.startsWith("/v1/tasks")) return Promise.resolve(json({ goals: [], tasks: [], total: 0 }));
    return Promise.resolve(json({ detail: "not here" }, 404));
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <Overview />
        <StartAfter repos={["o/a"]} value={[]} onChange={() => undefined} onNames={() => undefined} />
        <Announcer />
      </MemoryRouter>
    </MantineProvider>,
  );
  await screen.findByText("Open goals · 2");
  expect(screen.getByRole("link", { name: "Export" }).getAttribute("href")).toBe("/goals/g-1");
  expect(screen.getByRole("link", { name: "Docs" }).getAttribute("href")).toBe("/goals/g-2");
  await waitFor(() => expect(screen.queryByPlaceholderText("Reading the open goals")).toBeNull());
  expect(asked.filter((url) => url.startsWith("/v1/goals?status="))).toHaveLength(1);
  expect(asked.join(" ")).not.toMatch(/overview\/(report|ask)|narrative/);
});

test("Spent today shows the planner's figure and its top tasks, and reads no events itself", async () => {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    if (url.startsWith("/v1/overview/spend-today")) {
      return Promise.resolve(json({ day: "2026-12-12", spent_usd: "2512.5", top_usd: "2012.25", top: [{ task_id: "t-1", spent_usd: "2000" }, { task_id: "t-2", spent_usd: "12.25" }] }));
    }
    return Promise.resolve(json({ detail: "not here" }, 404));
  });
  render(<MantineProvider theme={theme}><MemoryRouter><TodaySpend /></MemoryRouter></MantineProvider>);
  await screen.findByText("$2,512.50 USD");
  const tile = screen.getByTestId("today-spend");
  expect(tile.textContent).toContain("Dec 12, 2026 UTC");
  expect(within(tile).getByTestId("today-top-total").textContent).toBe("Total of these 2: $2,012.25");
  expect(asked.filter((url) => url.startsWith("/v1/events"))).toEqual([]);
});

test("Spent today is read again once as the UTC day turns, and starts again at 0", async () => {
  fakeTime("2026-12-12T22:00:00Z");
  const reads: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    reads.push(url);
    const day = new Date().toISOString().slice(0, 10);
    return Promise.resolve(json({ day, spent_usd: day === "2026-12-12" ? "12.5" : "0", top: [] }));
  });
  render(<MantineProvider theme={theme}><MemoryRouter><TodaySpend /></MemoryRouter></MantineProvider>);
  await pass(2 * 3_600_000);
  expect(screen.getByTestId("today-spend").textContent).toContain("$12.50 USD");
  expect(reads).toHaveLength(1);
  await pass(PAST_DUE_MS);
  expect(screen.getByTestId("today-spend").textContent).toContain("$0.00 USD");
  expect(screen.getByTestId("today-spend").textContent).toContain("Dec 13, 2026 UTC");
  await pass(20 * 3_600_000);
  expect(reads).toHaveLength(2);
});

test("See what to do is a link to #needs-you and puts focus on the first item", async () => {
  draw();
  const tile = await screen.findByRole("link", { name: /Needs you/ });
  expect(tile.getAttribute("href")?.endsWith("#needs-you")).toBe(true);
  await screen.findByTestId("needs-you-approve_plan:g-1");
  fireEvent.click(tile);
  await waitFor(() => expect(document.activeElement).toBe(screen.getByTestId("needs-you-approve_plan:g-1")));
});

// Needs you is the planner's list, decided in one place (planner/needs.py), which asks a person only what they may
// answer: a Muxxy dev reads a goal Muxxy runs on itself, and its needs are a sysadmin's. The console adds no need of
// its own from what it reads of a goal, however stuck the goal looks.
test("a Muxxy dev's Needs you holds none of a system goal's needs, though the goal they read is stopped at its budget", async () => {
  const stopped = {
    id: "g-9", title: "Fix the planner's crash", statement: "", repos: ["o/a"], status: "budget_exhausted", audience: "sysadmin", owner: "system",
    mine: false, access: "read", moves: [], budget_state: "blocked", budget_alert: { state: "blocked", words: "stopped by its budget", title: "Over budget", says: "It stopped at its budget." },
  };
  const failed = { id: "t-9", title: "Guard the plan's length", status: "failed", goal_id: "g-9", mine: false, access: "read", standing: { moves: [] } };
  vi.stubGlobal("fetch", (url: string) => {
    if (url.startsWith("/v1/needs")) return Promise.resolve(json({ needs: [], waiting: [], informs: [], count: 0 }));
    if (url.startsWith("/v1/overview/activity")) return Promise.resolve(json({ items: [], more: false }));
    if (url.startsWith("/v1/supervisor")) return Promise.resolve(json({ every_seconds: 60, last_pass: null }));
    if (url.startsWith("/v1/goals")) return Promise.resolve(json({ goals: [stopped], total: 1 }));
    if (url.startsWith("/v1/tasks")) return Promise.resolve(json({ tasks: [failed], total: 1 }));
    return Promise.resolve(json({ detail: "not here" }, 404));
  });
  render(<MantineProvider theme={theme}><MemoryRouter><Overview /></MemoryRouter></MantineProvider>);
  expect((await screen.findAllByText("All good here.")).length).toBeGreaterThan(0);
  expect(screen.queryByTestId("needs-you-list")).toBeNull();
  expect(screen.queryByTestId("needs-you-failures")).toBeNull();
  expect(screen.queryAllByTestId(/^needs-you-(goal|task)-/)).toEqual([]);
});
