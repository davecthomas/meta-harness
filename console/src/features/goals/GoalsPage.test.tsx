import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from "react-router-dom";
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
      if (url.startsWith("/v1/conditions")) return { conditions: [] };
      const query = new URL(url, "http://x").searchParams;
      asked.push(query);
      const statuses = (query.get("status") ?? "").split(",").filter(Boolean);
      const found = goals.filter((g) => (!statuses.length || statuses.includes(String(g.status))) && (query.get("mine") !== "true" || g.mine));
      const from = Number(query.get("offset") ?? 0);
      return { goals: found.slice(from, from + Number(query.get("limit") ?? found.length)), total: found.length };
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

// A goal's cell under a heading, in the table (the phone's cards hold the same text).
function cell(id: string, heading: string): HTMLElement {
  const table = screen.getByTestId("rows-table");
  const at = within(table).getAllByRole("columnheader").findIndex((h) => h.textContent === heading);
  return within(table).getByTestId(`goal-${id}`).querySelectorAll("td")[at] as HTMLElement;
}

const MINE = owned("g-1", "My export", "active", "admin@example.com", "Admin", true, ["sweep", "pause", "cancel", "change", "follow_up"]);
const THEIRS = owned("g-2", "Their import", "active", "ana@example.com", "Ana", false, []);

test("a sysadmin's Goals page lists every user's goals with a User column, and Only mine keeps the address and lists their own", async () => {
  const asked = showGoals(["admin"], [MINE, THEIRS]);
  const table = within(await screen.findByTestId("rows-table"));
  expect((await table.findAllByText("Their import")).length).toBeGreaterThan(0);
  expect(table.getByText("User")).toBeTruthy();
  expect(within(cell("g-2", "User")).getByText("Ana")).toBeTruthy();
  expect(within(cell("g-1", "User")).getByText("Admin")).toBeTruthy();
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
  fireEvent.click(screen.getByLabelText("Select all"));
  expect((table.getByLabelText("Select My export") as HTMLInputElement).checked).toBe(true);
});

test("a sysadmin's Canceled list with none of their own draws no checkbox, and Delete has nothing to delete", async () => {
  const theirs = owned("g-2", "Their import", "canceled", "ana@example.com", "Ana", false, []);
  showGoals(["admin"], [theirs], "/goals?show=canceled");
  const table = within(await screen.findByTestId("rows-table"));
  expect((await table.findAllByText("Their import")).length).toBeGreaterThan(0);
  expect(screen.queryByLabelText("Select all")).toBeNull();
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
  expect(within(cell("g-1", "Cost")).getByText("$3.00")).toBeTruthy();
  expect(cell("g-2", "Cost").textContent).toBe("");
  expect(cell("g-2", "Budget").textContent).toBe("");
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

// Each heading, the sort the server is asked for when it is pressed first, and the direction that press takes.
const HEADINGS: [string, string, boolean][] = [
  ["Goal", "title", false],
  ["User", "user", false],
  ["Status", "status", false],
  ["Cost", "cost", true],
  ["Budget", "budget", true],
  ["Issues come from", "source", false],
  ["Label", "label", false],
  ["Repos", "repos", false],
  ["Created", "created", true],
];

const heading = (name: string) => within(screen.getByTestId("rows-table")).getByRole("button", { name: new RegExp(`^${name}`) });
const lastSort = (asked: URLSearchParams[]) => `${asked.at(-1)?.get("sort")}:${asked.at(-1)?.get("descending")}`;

test("the page opens sorted by Created, newest first, and asks the server for that order", async () => {
  const asked = showGoals(["admin"], [MINE, THEIRS]);
  await screen.findAllByText("My export");
  expect(lastSort(asked)).toBe("created:true");
  expect(within(screen.getByTestId("rows-table")).getByRole("columnheader", { name: /^Created/ }).getAttribute("aria-sort")).toBe("descending");
});

test.each(HEADINGS)("pressing %s asks the server to sort by %s from the first goal, and pressing it again reverses it", async (name, key, first) => {
  // Pressing the sorted heading reverses it, so each starts from another: Goal from the default, the rest from Goal.
  const asked = showGoals(["admin"], [MINE, THEIRS], name === "Goal" ? "/goals" : "/goals?sort=name&dir=asc");
  await screen.findAllByText("My export");
  fireEvent.click(heading(name));
  await waitFor(() => expect(lastSort(asked)).toBe(`${key}:${first}`));
  expect(asked.at(-1)?.get("offset")).toBe("0");
  fireEvent.click(heading(name));
  await waitFor(() => expect(lastSort(asked)).toBe(`${key}:${!first}`));
});

test("the next 50 goals ask for the same sort", async () => {
  const many = Array.from({ length: 60 }, (_, i) => owned(`g-${i}`, `Work ${i}`, "active", "admin@example.com", "Admin", true, []));
  const asked = showGoals(["admin"], many, "/goals?sort=cost&dir=desc");
  await screen.findAllByText("Work 0");
  const seen = vi.fn();
  vi.stubGlobal("IntersectionObserver", class { constructor(cb: (e: { isIntersecting: boolean }[]) => void) { seen(cb); cb([{ isIntersecting: true }]); } observe() {} disconnect() {} });
  fireEvent.click(heading("Status"));
  await waitFor(() => expect(asked.some((q) => q.get("limit") === "100" && q.get("sort") === "status")).toBe(true));
  expect(asked.filter((q) => q.get("limit") === "100").every((q) => q.get("sort") === "status" && q.get("descending") === "false")).toBe(true);
});

test("the filter and Only mine keep the sort, and the address holds it for a reload", async () => {
  const asked = showGoals(["admin"], [MINE, THEIRS], "/goals?sort=cost&dir=desc");
  await screen.findAllByText("My export");
  expect(lastSort(asked)).toBe("cost:true");
  fireEvent.click(screen.getByText("All"));
  await waitFor(() => expect(asked.at(-1)?.get("status")).toBeNull());
  expect(lastSort(asked)).toBe("cost:true");
  fireEvent.click(screen.getByLabelText("Only mine"));
  await waitFor(() => expect(asked.at(-1)?.get("mine")).toBe("true"));
  expect(lastSort(asked)).toBe("cost:true");
  const address = new URLSearchParams(screen.getByTestId("address").textContent ?? "");
  expect(address.get("sort")).toBe("cost");
  expect(address.get("dir")).toBe("desc");
});

test("the User heading shows, and sorts, only for a reader whose list holds other people's goals", async () => {
  showGoals([], [MINE], "/goals?sort=user");
  await screen.findAllByText("My export");
  const table = within(screen.getByTestId("rows-table"));
  expect(table.queryByRole("button", { name: /^User/ })).toBeNull();
  // An address that names User does not sort a list that has no such column.
  expect(table.getByRole("columnheader", { name: /^Created/ }).getAttribute("aria-sort")).toBe("descending");
});

test("on a phone the Sort by menu sets the same sort", async () => {
  const asked = showGoals(["admin"], [MINE, THEIRS]);
  await screen.findAllByText("My export");
  fireEvent.change(screen.getByLabelText("Sort by"), { target: { value: "cost" } });
  await waitFor(() => expect(lastSort(asked)).toBe("cost:true"));
  expect(screen.queryByLabelText("Sort goals")).toBeNull();
});

// A search by meaning (planner/goal_search.py). The fake planner gives the goals the filters keep, last first, so the
// page's own order would show; each is 10% less close than the one before. fails: what it answers a search instead,
// while it is set. reads: every path asked for.
function searchable(goals: ({ id: string } & Record<string, unknown>)[], at = "/goals", me: string[] | Served = ["admin"]) {
  const world = { goals, reads: [] as string[], fails: "" };
  const served: Served = Array.isArray(me) ? { roles: me } : me;
  const answer = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
  vi.stubGlobal("fetch", (path: string) => {
    world.reads.push(path);
    const { pathname, searchParams: asked } = new URL(path, "http://x");
    if (pathname !== "/v1/goals") return answer(world.goals.find((g) => pathname === `/v1/goals/${g.id}`) ?? { detail: "not here" });
    const statuses = (asked.get("status") ?? "").split(",").filter(Boolean);
    const health = asked.get("system_health");
    const found = world.goals.filter((g) =>
      (!statuses.length || statuses.includes(String(g.status))) && (asked.get("mine") !== "true" || g.mine) && (health === null || health === String(g.audience === "sysadmin")));
    if (!asked.get("q")) return answer({ goals: found, total: found.length });
    if (world.fails) return answer({ detail: world.fails }, 409);
    return answer({ goals: [...found].reverse().slice(0, 10).map((g, i) => ({ ...g, similarity: 0.9 - i / 10 })), total: Math.min(found.length, 10) });
  });
  const Address = () => <><span data-testid="address">{useLocation().search}</span><button onClick={useBack()}>Back</button></>;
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
  return world;
}
const useBack = () => {
  const navigate = useNavigate();
  return () => navigate(-1);
};
const box = () => screen.getByRole("textbox", { name: "Search goals" }) as HTMLInputElement;
const address = () => Object.fromEntries(new URLSearchParams(screen.getByTestId("address").textContent ?? ""));
const picked = () => (screen.getAllByRole("radio") as HTMLInputElement[]).find((r) => r.checked)?.value;
// The goals the table shows, in its order.
const listed = () => [...document.querySelectorAll<HTMLElement>('[data-testid="rows-table"] tr[data-testid^="goal-"]')].map((row) => row.dataset.testid!.slice(5));
const searches = (reads: string[]) => reads.filter((path) => path.includes("q="));
const headings = () => within(screen.getByTestId("rows-table")).getAllByRole("columnheader").map((h) => h.textContent);

const OPEN_ONE = owned("g-1", "Fix the login", "active", "admin@example.com", "Admin", true, []);
const OPEN_TWO = owned("g-2", "Sign people in", "active", "ana@example.com", "Ana", false, []);
const MET = owned("g-3", "Export invoices", "met", "admin@example.com", "Admin", true, []);
const GOALS = [OPEN_ONE, OPEN_TWO, MET];

test("a search shows the closest of every goal in the planner's order, each with its similarity after its title, and clearing it brings the list back", async () => {
  const world = searchable(GOALS, "/goals?sort=name&dir=asc");
  await waitFor(() => expect(listed()).toEqual(["g-1", "g-2"]));
  expect(headings()).not.toContain("Similarity");
  fireEvent.change(box(), { target: { value: "  sign in  " } });
  await waitFor(() => expect(listed()).toEqual(["g-3", "g-2", "g-1"]));

  expect(searches(world.reads)).toEqual(["/v1/goals?q=sign+in&system_health=false"]);
  expect(address()).toEqual({ sort: "name", dir: "asc", q: "sign in" });
  expect(headings().slice(0, 3)).toEqual(["Goal", "Similarity", "User"]);
  expect([cell("g-3", "Similarity").textContent, cell("g-1", "Similarity").textContent]).toEqual(["90%", "70%"]);
  expect(within(screen.getByTestId("rows-table")).getByRole("link", { name: "Export invoices" }).getAttribute("href")).toBe("/goals/g-3");
  // No heading sorts while the closest is first.
  expect(within(screen.getByTestId("rows-table")).queryByRole("button", { name: /^Cost/ })).toBeNull();
  expect(screen.queryByLabelText("Sort by")).toBeNull();
  expect(picked()).toBe("all");
  expect(screen.getByText("3 closest goals")).toBeTruthy();
  expect(screen.getByTestId("goal-totals").textContent).toMatch(/^3 closest goals: \$0.00 spent/);

  fireEvent.click(screen.getByLabelText("Clear search"));
  await waitFor(() => expect(listed()).toEqual(["g-1", "g-2"]));
  expect(address()).toEqual({ sort: "name", dir: "asc" });
  expect([box().value, picked()]).toEqual(["", "open"]);
  expect(heading("Goal")).toBeTruthy();
  expect(headings()).not.toContain("Similarity");
  expect(screen.getByText("2 of 2")).toBeTruthy();
});

test("a filter the person picks and Only mine narrow a search, and stay after it", async () => {
  const world = searchable(GOALS, "/goals?q=login");
  await waitFor(() => expect(listed()).toHaveLength(3));
  fireEvent.click(screen.getByText("Open"));
  await waitFor(() => expect(listed()).toEqual(["g-2", "g-1"]));
  fireEvent.click(screen.getByLabelText("Only mine"));
  await waitFor(() => expect(listed()).toEqual(["g-1"]));
  const last = new URLSearchParams(searches(world.reads).at(-1)!.split("?")[1]);
  expect([last.get("mine"), last.get("status")?.includes("active"), last.get("status")?.includes("met")]).toEqual(["true", true, false]);
  expect(screen.getByText("1 closest goal")).toBeTruthy();
  fireEvent.click(screen.getByLabelText("Clear search"));
  await waitFor(() => expect(address()).toEqual({ show: "open", mine: "1" }));
});

test("the search in the address opens the page on it, Back undoes a search in one step, and Enter searches at once", async () => {
  const world = searchable(GOALS);
  await waitFor(() => expect(listed()).toHaveLength(2));
  fireEvent.change(box(), { target: { value: "log" } });
  fireEvent.keyDown(box(), { key: "Enter" });
  expect(address()).toEqual({ q: "log" });
  fireEvent.change(box(), { target: { value: "login" } });
  fireEvent.keyDown(box(), { key: "Enter" });
  await waitFor(() => expect(listed()).toHaveLength(3));
  // Enter on the search already shown runs it once more.
  const before = searches(world.reads).length;
  fireEvent.keyDown(box(), { key: "Enter" });
  await waitFor(() => expect(searches(world.reads)).toHaveLength(before + 1));
  fireEvent.click(screen.getByText("Back"));
  await waitFor(() => expect(box().value).toBe(""));
  await waitFor(() => expect(listed()).toEqual(["g-1", "g-2"]));
  expect(address()).toEqual({});
});

test("a goal that changes shows in place in a search, keeps its similarity and starts no search", async () => {
  const world = searchable(GOALS, "/goals?q=login");
  await waitFor(() => expect(listed()).toHaveLength(3));
  world.goals = [{ ...OPEN_ONE, title: "Fix the login page", status: "paused" }, OPEN_TWO, MET, owned("g-4", "Login by passkey", "active", "admin@example.com", "Admin", true, [])];
  await act(() => changed([{ kinds: ["goal"], goal: "g-1" }, { kinds: ["goal"], goal: "g-4" }]));
  await waitFor(() => expect(within(screen.getByTestId("rows-table")).getByText("Fix the login page")).toBeTruthy());
  await act(() => changed({ kinds: ["spend"] }));
  expect(listed()).toEqual(["g-3", "g-2", "g-1"]);
  expect(cell("g-1", "Similarity").textContent).toBe("70%");
  expect(searches(world.reads)).toHaveLength(1);
});

test("a search that fails keeps the goals shown, says why and how to search again", async () => {
  const world = searchable(GOALS);
  await waitFor(() => expect(listed()).toEqual(["g-1", "g-2"]));
  world.fails = "The embed job has no model to turn text into numbers. A sysadmin picks one under Configuration, AI models.";
  fireEvent.change(box(), { target: { value: "login" } });
  const alert = within(await screen.findByTestId("error-alert"));
  expect(alert.getByText(world.fails)).toBeTruthy();
  expect(alert.getByText("To search again, press Enter in the search box.")).toBeTruthy();
  expect(listed()).toEqual(["g-1", "g-2"]);
  expect(headings()).not.toContain("Similarity");
  world.fails = "";
  fireEvent.keyDown(box(), { key: "Enter" });
  await waitFor(() => expect(listed()).toEqual(["g-3", "g-2", "g-1"]));
  expect(screen.queryByTestId("error-alert")).toBeNull();
});

test("a search with no goal to look through says which filter to change, and the list with nothing open still shows Met", async () => {
  searchable([MET, { ...MET, id: "g-5", mine: false }], "/goals?q=login&show=canceled");
  expect(await screen.findByText("No canceled goal to search. Choose All to search every goal.")).toBeTruthy();
  // Clearing the filter's empty search must not read as a list with nothing open.
  fireEvent.click(screen.getByText("All"));
  await waitFor(() => expect(listed()).toEqual(["g-5", "g-3"]));
});

test("a search of only their own goals, with none, says to turn Only mine off", async () => {
  searchable([OPEN_TWO], "/goals?q=login&mine=1");
  expect(await screen.findByText("You have no goal to search. Turn off Only mine to search every goal you can see.")).toBeTruthy();
});

test("with nothing open and no filter picked, the list shows Met and a search still looks through every goal", async () => {
  const canceled = owned("g-6", "Old login", "canceled", "admin@example.com", "Admin", true, []);
  searchable([MET, canceled]);
  await waitFor(() => expect(listed()).toEqual(["g-3"]));
  expect(picked()).toBe("met");
  fireEvent.change(box(), { target: { value: "login" } });
  await waitFor(() => expect(listed()).toEqual(["g-6", "g-3"]));
  fireEvent.click(screen.getByLabelText("Clear search"));
  await waitFor(() => expect(listed()).toEqual(["g-3"]));
});

test("a list with nothing in it, shown until the next one lands, does not open the next one on Met", async () => {
  searchable([OPEN_TWO, { ...MET, mine: false }], "/goals?mine=1");
  expect(await screen.findByText(/^No goal is met yet/)).toBeTruthy();
  fireEvent.click(screen.getByLabelText("Only mine"));
  await waitFor(() => expect(listed()).toEqual(["g-2"]));
  expect(picked()).toBe("open");
});

test("System Health Goals searches only its goals, and the Goals page none of them", async () => {
  const system = { ...owned("g-7", "Fix the login crash", "active", "Muxxy", "Muxxy", false, []), audience: "sysadmin" };
  const dev = searchable([...GOALS, system], "/system?q=login", DEV);
  await waitFor(() => expect(listed()).toEqual(["g-7"]));
  expect(searches(dev.reads)).toEqual(["/v1/goals?q=login&system_health=true"]);
});
