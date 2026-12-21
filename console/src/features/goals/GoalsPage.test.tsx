import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { changed } from "../../data";
import { GoalsPage } from "./GoalsPage";
import { theme } from "../../theme";
import { AccessProvider, accessOf, type Served } from "../../access";

afterEach(() => vi.unstubAllGlobals());

const goal = (id: string, title: string, status: string) => ({
  id, title, statement: title, status, repos: ["o/r"], label: null, modality: "fix", created_at: "2026-12-01T00:00:00Z", max_usd: null, cost_usd: "0", cost_unknown: false,
});

test("the Goals page reads its list through the store: a goal that changes shows in place, and one that ends leaves Open", async () => {
  const goals = [goal("g-1", "First work", "active"), goal("g-2", "Second work", "planning")];
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    if (url.startsWith("/v1/goals")) asked.push(url);
    const statuses = (new URL(url, "http://x").searchParams.get("status") ?? "").split(",").filter(Boolean);
    const found = goals.filter((g) => !statuses.length || statuses.includes(g.status));
    return Promise.resolve(new Response(JSON.stringify({ goals: found, total: found.length }), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/goals"]}>
        <Routes>
          <Route path="/goals" element={<GoalsPage />} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
  expect((await screen.findAllByText("First work")).length).toBeGreaterThan(0);
  expect(asked).toHaveLength(1);

  goals[0] = { ...goals[0], title: "First work, renamed", statement: "First work, renamed" };
  goals[1] = { ...goals[1], status: "met" };
  await act(() => changed({ kinds: ["goal"] }));
  await waitFor(() => expect(screen.getAllByText("First work, renamed").length).toBeGreaterThan(0));
  expect(screen.queryAllByText("Second work")).toHaveLength(0);
});

// Whose goals the planner serves: the owner's address and first name, whether the reader may change it, and the
// moves the reader may make (planner/goal_moves.py).
const owned = (id: string, title: string, status: string, owner: string, ownerName: string, mine: boolean, moves: string[]) => ({
  ...goal(id, title, status), owner, owner_name: ownerName, mine, moves,
});

// The page over a fake planner. me: what /v1/me says of the reader, their roles or the areas they read (access.ts);
// roles alone are a server from before areas. Each goals read is recorded with its query.
function showGoals(me: string[] | Served, goals: ({ id: string } & Record<string, unknown>)[], at = "/goals") {
  const served: Served = Array.isArray(me) ? { roles: me } : me;
  const asked: URLSearchParams[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    const body = (() => {
      if (url.startsWith("/v1/me")) return { identity: "admin@example.com", ...served };
      const query = new URL(url, "http://x").searchParams;
      asked.push(query);
      const statuses = (query.get("status") ?? "").split(",").filter(Boolean);
      const found = goals.filter((g) => (!statuses.length || statuses.includes(String(g.status))) && (query.get("mine") !== "true" || g.mine));
      return { goals: found, total: found.length };
    })();
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  const Address = () => <span data-testid="address">{useLocation().search}</span>;
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={[at]}>
        <Routes>
          <Route path="/goals" element={<AccessProvider value={accessOf(served)}><GoalsPage /><Address /></AccessProvider>} />
          <Route path="/system" element={<AccessProvider value={accessOf(served)}><GoalsPage system /><Address /></AccessProvider>} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
  return asked;
}

const MINE = owned("g-1", "My export", "active", "admin@example.com", "Admin", true, ["sweep", "pause", "cancel", "change", "follow_up"]);
const THEIRS = owned("g-2", "Their import", "active", "ana@example.com", "Ana", false, []);

test("a sysadmin's Goals page lists every user's goals with a User column, and Only mine keeps the address and lists their own", async () => {
  const asked = showGoals(["admin"], [MINE, THEIRS]);
  const table = within(await screen.findByTestId("rows-table"));
  expect((await table.findAllByText("Their import")).length).toBeGreaterThan(0);
  expect(table.getByText("User")).toBeTruthy();
  expect(within(screen.getByTestId("user-g-2")).getByText("Ana")).toBeTruthy();
  expect(within(screen.getByTestId("user-g-1")).getByText("Admin")).toBeTruthy();
  // Every user's goals: the read asks for no Only mine.
  await waitFor(() => expect(asked.at(-1)?.get("mine")).toBeNull());

  fireEvent.click(screen.getByLabelText("Only mine"));
  await waitFor(() => expect(screen.getByTestId("address").textContent).toBe("?mine=1"));
  await waitFor(() => expect(asked.at(-1)?.get("mine")).toBe("true"));
  // The list is drawn again for the new read, so it is found again.
  await waitFor(() => expect(within(screen.getByTestId("rows-table")).queryAllByText("Their import")).toHaveLength(0));
  expect(within(screen.getByTestId("rows-table")).getAllByText("My export").length).toBeGreaterThan(0);

  // Another filter keeps Only mine.
  fireEvent.click(screen.getByText("All"));
  await waitFor(() => expect(new URLSearchParams(screen.getByTestId("address").textContent ?? "").get("mine")).toBe("1"));
});

test("Only mine in the address opens a sysadmin's page on their own goals", async () => {
  const asked = showGoals(["admin"], [MINE, THEIRS], "/goals?mine=1");
  expect((await screen.findAllByText("My export")).length).toBeGreaterThan(0);
  expect((screen.getByLabelText("Only mine") as HTMLInputElement).checked).toBe(true);
  expect(screen.queryAllByText("Their import")).toHaveLength(0);
  expect(asked.every((query) => query.get("mine") === "true")).toBe(true);
});

test("a user's Goals page has no User column and no Only mine, and reads their own goals", async () => {
  const asked = showGoals([], [MINE]);
  const table = within(await screen.findByTestId("rows-table"));
  expect((await table.findAllByText("My export")).length).toBeGreaterThan(0);
  expect(table.queryByText("User")).toBeNull();
  expect(screen.queryByLabelText("Only mine")).toBeNull();
  expect(screen.queryByTestId("user-g-1")).toBeNull();
  expect(asked.every((query) => query.get("mine") === "true")).toBe(true);
});

test("under Canceled, only a goal whose row offers delete can be checked: a sysadmin deletes none of another user's", async () => {
  const mine = owned("g-1", "My export", "canceled", "admin@example.com", "Admin", true, ["reopen", "follow_up", "delete"]);
  const theirs = owned("g-2", "Their import", "canceled", "ana@example.com", "Ana", false, []);
  showGoals(["admin"], [mine, theirs], "/goals?show=canceled");
  const table = within(await screen.findByTestId("rows-table"));
  expect((await table.findAllByText("Their import")).length).toBeGreaterThan(0);
  expect(table.getByLabelText("Select My export")).toBeTruthy();
  expect(table.queryByLabelText("Select Their import")).toBeNull();
  fireEvent.click(table.getByLabelText("Select all"));
  expect((table.getByLabelText("Select My export") as HTMLInputElement).checked).toBe(true);
});

test("a sysadmin's Canceled list with none of their own draws no checkbox, and Delete has nothing to delete", async () => {
  const theirs = owned("g-2", "Their import", "canceled", "ana@example.com", "Ana", false, []);
  showGoals(["admin"], [theirs], "/goals?show=canceled");
  const table = within(await screen.findByTestId("rows-table"));
  expect((await table.findAllByText("Their import")).length).toBeGreaterThan(0);
  expect(table.queryByLabelText("Select all")).toBeNull();
  expect(table.queryByLabelText("Select Their import")).toBeNull();
  expect((screen.getByRole("button", { name: "Delete 0 goals" }) as HTMLButtonElement).disabled).toBe(true);
});

// A Muxxy dev reads the goals the devs share on Muxxy's repo, and each of those is its owner's to change and to pay
// for: the planner leaves out every spend field, so the page draws nothing for its cost and budget, never $0.
const DEV: Served = { roles: ["operator"], areas: { own_goal: "change", system_goal: "read", team_goal: "read" } };

test("a Muxxy dev's Goals page lists the devs' shared goals by whose they are, and shows no spend of a teammate's", async () => {
  const mine = { ...owned("g-1", "My export", "active", "dev@example.com", "Dev", true, ["pause", "cancel", "change"]), max_usd: "20.00", cost_usd: "3.00" };
  const { max_usd: _budget, cost_usd: _cost, cost_unknown: _unknown, ...shown } = owned("g-2", "Their import", "active", "ana@example.com", "Ana", false, []);
  const asked = showGoals(DEV, [mine, { ...shown, access: "read" }]);
  const table = within(await screen.findByTestId("rows-table"));
  expect((await table.findAllByText("Their import")).length).toBeGreaterThan(0);
  expect(table.getByText("User")).toBeTruthy();
  expect(screen.getByLabelText("Only mine")).toBeTruthy();
  await waitFor(() => expect(asked.at(-1)?.get("mine")).toBeNull());
  expect(within(screen.getByTestId("cost-g-1")).getByText("$3.00")).toBeTruthy();
  expect(screen.getByTestId("cost-g-2").textContent).toBe("");
  expect(screen.getByTestId("budget-g-2").textContent).toBe("");
  expect(screen.getByTestId("goal-totals").textContent).toBe("2 goals listed: $3.00 spent of $20.00 budgeted. This leaves out a teammate's goal, whose spend only its owner sees.");
});

test("System Health Goals lists a Muxxy dev the goals Muxxy runs on itself, which they read and do not change", async () => {
  const system = { ...owned("g-9", "Fix the planner's crash", "active", "system", "Muxxy", false, []), audience: "sysadmin", access: "read" };
  const asked = showGoals(DEV, [system], "/system");
  expect((await screen.findAllByText("Fix the planner's crash")).length).toBeGreaterThan(0);
  expect(asked.every((query) => query.get("mine") === null)).toBe(true);
});

test("a new filter keeps the old rows on screen until its read answers, then shows the new rows", async () => {
  const goals = [{ ...goal("g-1", "Mine work", "active"), mine: true }, { ...goal("g-2", "Other work", "active"), mine: false }];
  let release: () => void = () => {};
  const held = new Promise<void>((resolve) => { release = resolve; });
  const json = (found: unknown[]) => new Response(JSON.stringify({ goals: found, total: found.length }), { status: 200, headers: { "Content-Type": "application/json" } });
  vi.stubGlobal("fetch", async (url: string) => {
    const mine = new URL(url, "http://x").searchParams.get("mine") === "true";
    if (mine) await held;
    return json(mine ? goals.filter((g) => g.mine) : goals);
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/goals"]}>
        <Routes>
          <Route path="/goals" element={<GoalsPage />} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
  expect((await screen.findAllByText("Other work")).length).toBeGreaterThan(0);
  fireEvent.click(screen.getByLabelText("Only mine"));
  await act(async () => { await Promise.resolve(); });
  expect(screen.getAllByText("Other work").length).toBeGreaterThan(0);
  release();
  await waitFor(() => expect(screen.queryAllByText("Other work")).toHaveLength(0));
  expect(screen.getAllByText("Mine work").length).toBeGreaterThan(0);
});
