import { fireEvent, render, screen } from "@testing-library/react";
import { Link, MemoryRouter } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { IconUsers } from "@tabler/icons-react";
import { afterEach, expect, test, vi } from "vitest";
import { GoalHistory, SystemHealthGoals } from "../features/goals/GoalHistory";
import { AccessProvider, accessOf } from "../access";
import { feature as tasks } from "../features/tasks";
import { forgetNeeds } from "../features/overview/needsYou";
import { AdminMenu } from "./AdminMenu";
import { HelpNav } from "../features/help/HelpNav";
import { theme } from "../theme";

// The left pane lists every goal and task, current and past, and folds the admin pages into one entry.

afterEach(() => vi.unstubAllGlobals());

function respond(body: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
}

const goal = (id: string, title: string, status: string) => ({
  id, title, statement: title, status, started_at: "2026-11-10T00:00:00Z", repos: ["o/r"], label: null, modality: "fix",
});
const task = (id: string, title: string, status: string) => ({ id, title, status, goal_id: null });

// Whether a goals read asks for the ones that ended, as the pane's past list does.
const ended = (url: string) => (new URL(url, "http://x").searchParams.get("status") ?? "").includes("met");

function show(element: React.ReactElement, path = "/") {
  return render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={[path]}>{element}</MemoryRouter>
    </MantineProvider>,
  );
}

test("goals list current ones first and past ones folded away, and a goal opens to its tasks", async () => {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    if (url.startsWith("/v1/goals")) return respond(ended(url) ? { goals: [goal("g-2", "Old work", "met")], total: 1 } : { goals: [goal("g-1", "Console UX", "active")], total: 1 });
    if (url.includes("goal_id=g-1")) return respond({ tasks: [task("t-1", "Fix the badge", "running")], total: 1 });
    return respond({ detail: "not stubbed" }, 404);
  });
  show(<GoalHistory />);

  expect((await screen.findByRole("link", { name: /Console UX/ })).getAttribute("href")).toBe("/goals/g-1");
  expect(screen.queryByRole("link", { name: /Old work/ })).toBeNull();
  expect(asked.some((u) => u.includes("goal_id"))).toBe(false);

  fireEvent.click(screen.getByRole("button", { name: "Open Console UX" }));
  expect((await screen.findByRole("link", { name: /Fix the badge/ })).getAttribute("href")).toBe("/tasks/t-1");
  expect(screen.getByRole("img", { name: "Working" })).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "Past goals (1)" }));
  expect(await screen.findByRole("link", { name: /Old work/ })).toBeTruthy();
});

test("open goals are listed with the latest activity first, whatever their creation order", async () => {
  const at = (id: string, title: string, created: string, active: string) => ({ ...goal(id, title, "active"), created_at: created, active_at: active });
  vi.stubGlobal("fetch", (url: string) => {
    if (url.startsWith("/v1/goals")) {
      return respond(ended(url) ? { goals: [], total: 0 } : { goals: [
        at("g-1", "Newest made", "2026-11-03T00:00:00Z", "2026-11-03T00:00:00Z"),
        at("g-2", "Oldest made", "2026-11-01T00:00:00Z", "2026-11-09T00:00:00Z"),
        at("g-3", "Middle made", "2026-11-02T00:00:00Z", "2026-11-05T00:00:00Z"),
      ], total: 3 });
    }
    return respond({ detail: "not stubbed" }, 404);
  });
  show(<GoalHistory />);
  await screen.findByRole("link", { name: /Oldest made/ });
  const names = screen.getAllByRole("link").map((l) => l.textContent ?? "");
  expect(names.findIndex((n) => /Oldest made/.test(n))).toBeLessThan(names.findIndex((n) => /Middle made/.test(n)));
  expect(names.findIndex((n) => /Middle made/.test(n))).toBeLessThan(names.findIndex((n) => /Newest made/.test(n)));
});

test("the goal whose page is open starts open", async () => {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    if (url.startsWith("/v1/goals")) return respond({ goals: [goal("g-1", "Console UX", "active")], total: 1 });
    if (url.includes("goal_id=g-1")) return respond({ tasks: [], total: 0 });
    return respond({ detail: "not stubbed" }, 404);
  });
  show(<GoalHistory />, "/goals/g-1");

  // Open: its task list was asked for. An empty list says why, as the goal's Work tab does.
  await vi.waitFor(() => expect(asked.some((url) => url.includes("goal_id=g-1"))).toBe(true));
  expect(await screen.findByText("No issues yet. Pick issues with Add issues.")).toBeTruthy();
});

test("Tasks in the pane links to the Tasks page and lists no tasks under it", () => {
  const entry = tasks.nav.find((n) => n.label === "Tasks");
  expect(entry?.to).toBe("/tasks");
  expect(entry?.history).toBeUndefined();
});

test("a list that could not be read says why and what to do", async () => {
  vi.stubGlobal("fetch", () => respond({ detail: "the planner did not answer" }, 503));
  show(<GoalHistory />);

  expect(await screen.findByText("Could not read the goals: the planner did not answer. The page tries again in 30 seconds.")).toBeTruthy();
});

test("the admin pages are one entry that opens a menu on a click, highlighted while one of them shows", async () => {
  const items = [{ label: "Users", to: "/sysadmin/users", icon: IconUsers }];
  const { unmount } = show(<AdminMenu items={items} />, "/goals");
  expect(screen.queryByRole("menuitem", { name: "Users" })).toBeNull();
  expect(screen.getByRole("button", { name: "Sysadmin" }).hasAttribute("data-active")).toBe(false);
  fireEvent.click(screen.getByRole("button", { name: "Sysadmin" }));
  expect((await screen.findByRole("menuitem", { name: "Users" })).getAttribute("href")).toBe("/sysadmin/users");
  unmount();

  show(<AdminMenu items={items} />, "/sysadmin/users");
  expect(screen.getByRole("button", { name: "Sysadmin" }).hasAttribute("data-active")).toBe(true);
});

test("the pane shows the first few of a long list and links to the page that has them all", async () => {
  vi.stubGlobal("fetch", (url: string) => {
    if (url.startsWith("/v1/goals")) {
      const open = Array.from({ length: 14 }, (_, i) => goal(`g-${i}`, `Open goal ${i}`, "active"));
      const past = Array.from({ length: 25 }, (_, i) => goal(`p-${i}`, `Past goal ${i}`, "met"));
      // The pane reads past goals a page at a time: the server answers the newest and the count of them all.
      return respond(ended(url) ? { goals: past.slice(0, Number(new URL(url, "http://x").searchParams.get("limit"))), total: 25 } : { goals: open, total: 14 });
    }
    return respond({ tasks: Array.from({ length: 13 }, (_, i) => task(`t-${i}`, `Working ${i}`, "running")), total: 13 });
  });
  const { unmount } = show(<GoalHistory />);

  expect(await screen.findByRole("link", { name: /Open goal 9/ })).toBeTruthy();
  expect(screen.queryByRole("link", { name: /Open goal 10/ })).toBeNull();
  expect(screen.getByRole("link", { name: "All 14 open goals" }).getAttribute("href")).toBe("/goals?show=open");
  fireEvent.click(screen.getByRole("button", { name: "Past goals (25)" }));
  expect((await screen.findByRole("link", { name: "All 25 past goals" })).getAttribute("href")).toBe("/goals?show=ended");
  expect(screen.queryByRole("link", { name: /Past goal 20/ })).toBeNull();
  unmount();
});

test("a goal's tasks show what needs you first, then work going on, then waiting, with finished ones folded away", async () => {
  const t = (id: string, name: string, status: string, extra: Record<string, unknown> = {}) => ({ ...task(id, `${name} title`, status), name, task_type: "bug", pr_url: null, ...extra });
  forgetNeeds();
  vi.stubGlobal("fetch", (url: string) => {
    // Which task needs you is the one list's to say: it asks about the stuck one, and not the held one.
    if (url === "/v1/needs") return respond({ needs: [{ key: "task-t-u", asks: "Decide on the review", title: "Stuck one title", what: "Its review left findings.", ref: "", action: "settle_review", task_id: "t-u", goal_id: "g-1", goal: "Console UX", since: "", label: "" }] });
    if (url.startsWith("/v1/goals")) return respond({ goals: [goal("g-1", "Console UX", "active")], total: 1 });
    if (url.includes("goal_id=g-1"))
      return respond({
        tasks: [
          t("t-q", "Waiting one", "queued"),
          t("t-c", "Shipped one", "closed"),
          t("t-h", "Held one", "failed", { shown: "waits_outside", standing: { owner: "outside", system: "actions", reason: "GitHub Actions is down." } }),
          t("t-r", "Working one", "running"),
          t("t-x", "Dropped one", "canceled"),
          t("t-u", "Stuck one", "review_unresolved"),
          t("t-p", "Plan run", "closed", { task_type: "plan" }),
        ],
        total: 7,
      });
    return respond({ detail: "not stubbed" }, 404);
  });
  show(<GoalHistory />, "/goals/g-1");

  await screen.findByText("Working one");
  await screen.findByRole("img", { name: "Needs you" });
  const shown = screen.getAllByRole("link").map((a) => a.textContent).filter((text) => text !== "Console UX");
  expect(shown).toEqual(["Stuck one", "Working one", "Waiting one", "Held one"]);
  expect(screen.queryByText("Plan run")).toBeNull();

  // Each status reads from its icon's shape and its words on hover, not from a color alone. A failed task an
  // outside system holds shows as waiting on it, never as failed.
  expect(screen.getByRole("img", { name: "Waiting on a service" })).toBeTruthy();
  expect(screen.queryByRole("img", { name: "Failed" })).toBeNull();
  expect(screen.getByRole("img", { name: "Working" }).querySelector(".mh-spin")).toBeTruthy();
  expect(screen.getByRole("img", { name: "Queued" }).getAttribute("title")).toContain("It has not started");

  // Done ones fold into one row at the top, which says how many of all are done.
  const doneRow = screen.getByText("2 of 6 done");
  expect(doneRow.compareDocumentPosition(screen.getByText("Stuck one")) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  fireEvent.click(doneRow);
  expect((await screen.findByText("Dropped one")).style.textDecoration).toBe("line-through");
  expect(screen.getByText("Shipped one").style.textDecoration).not.toBe("line-through");
});

test("System health's goals and their tasks are in a section of their own, drawn as every goal is, for the sysadmin", async () => {
  vi.stubGlobal("fetch", (url: string) => {
    if (url.startsWith("/v1/goals")) {
      return respond({ goals: [goal("g-1", "Console UX", "active"), { ...goal("g-fix", "Fix the sweep", "active"), audience: "sysadmin" }], total: 2 });
    }
    if (url.includes("goal_id=g-fix")) return respond({ tasks: [{ ...task("t-fix", "Mend it", "running"), goal_id: "g-fix" }], total: 1 });
    return respond({ tasks: [{ ...task("t-fix", "Mend it", "running"), goal_id: "g-fix" }, { ...task("t-1", "Draw it", "running"), goal_id: "g-1" }], total: 2 });
  });
  const goals = show(<GoalHistory />);
  expect(await screen.findByRole("link", { name: /Console UX/ })).toBeTruthy();
  expect(screen.queryByRole("link", { name: /Fix the sweep/ })).toBeNull();
  goals.unmount();

  const system = show(<AccessProvider value={accessOf({ roles: ["admin"] })}><SystemHealthGoals /></AccessProvider>, "/goals/g-fix");
  expect((await screen.findByRole("link", { name: /Fix the sweep/ })).getAttribute("href")).toBe("/goals/g-fix");
  expect(screen.queryByRole("link", { name: /Console UX/ })).toBeNull();
  // Its tasks are under it, as under any goal.
  expect((await screen.findByRole("link", { name: /Mend it/ })).getAttribute("href")).toBe("/tasks/t-fix");
  system.unmount();
});

test("a goal not started says in the pane when its tasks appear", async () => {
  vi.stubGlobal("fetch", (url: string) => {
    if (url.startsWith("/v1/goals")) return respond({ goals: [{ ...goal("g-1", "Console UX", "paused"), started_at: null }], total: 1 });
    if (url.includes("goal_id=g-1")) return respond({ tasks: [], total: 0 });
    return respond({ detail: "not stubbed" }, 404);
  });
  show(<GoalHistory />, "/goals/g-1");
  expect(await screen.findByText("No tasks yet. They appear when the goal starts.")).toBeTruthy();
});

test("a split issue's own closed task is not one of the goal's tasks in the pane, as the Board counts it", async () => {
  const t = (id: string, status: string) => ({ ...task(id, `Task ${id}`, status), name: `Task ${id}`, task_type: "bug", pr_url: null });
  const issue = (ref: string, task_id: string, card: boolean) => ({ ref, task_id, card });
  forgetNeeds();
  vi.stubGlobal("fetch", (url: string) => {
    if (url === "/v1/needs") return respond({ needs: [] });
    if (url.startsWith("/v1/goals/g-1/issues")) return respond({ goal_id: "g-1", issues: [issue("o/r#1", "t-1", false), issue("o/r#2", "t-2", true), issue("o/r#3", "t-3", true)] });
    if (url.startsWith("/v1/goals")) return respond({ goals: [goal("g-1", "Console UX", "active")], total: 1 });
    if (url.includes("goal_id=g-1")) return respond({ tasks: [t("t-1", "closed"), t("t-2", "closed"), t("t-3", "running")], total: 3 });
    return respond({ detail: "not stubbed" }, 404);
  });
  show(<GoalHistory />, "/goals/g-1");

  expect(await screen.findByText("1 of 2 done")).toBeTruthy();
  expect(screen.queryByText("1 of 3 done")).toBeNull();
  expect(screen.queryByText("2 of 3 done")).toBeNull();
});

test("a split issue whose own task is still running shows in the pane", async () => {
  const t = (id: string, status: string) => ({ ...task(id, `Task ${id}`, status), name: `Task ${id}`, task_type: "bug", pr_url: null });
  forgetNeeds();
  vi.stubGlobal("fetch", (url: string) => {
    if (url === "/v1/needs") return respond({ needs: [] });
    // The planner serves a card for a split issue still at work.
    if (url.startsWith("/v1/goals/g-1/issues")) return respond({ goal_id: "g-1", issues: [{ ref: "o/r#1", task_id: "t-1", card: true }] });
    if (url.startsWith("/v1/goals")) return respond({ goals: [goal("g-1", "Console UX", "active")], total: 1 });
    if (url.includes("goal_id=g-1")) return respond({ tasks: [t("t-1", "running")], total: 1 });
    return respond({ detail: "not stubbed" }, 404);
  });
  show(<GoalHistory />, "/goals/g-1");
  expect(await screen.findByText("Task t-1")).toBeTruthy();
});

const helpList = (roles: string[], path: string) =>
  show(<AccessProvider value={accessOf({ roles })}><HelpNav /></AccessProvider>, path);

test("Help's list marks the section being read", () => {
  helpList(["admin"], "/help/issues");
  expect(screen.getByRole("link", { name: "Issues" }).getAttribute("aria-current")).toBe("page");
  expect(screen.getByRole("link", { name: "Get started" }).getAttribute("aria-current")).toBeNull();
});

test("Help's list leaves out a section the person can read no topic of, as the Contents list does", () => {
  helpList([], "/help");
  expect(screen.getByRole("link", { name: "Get started" })).toBeTruthy();
  expect(screen.queryByRole("link", { name: "For Muxxy devs" })).toBeNull();
});

test("For sysadmins starts closed, opens when pressed, and opens by itself under one of its pages", () => {
  const closed = helpList(["admin"], "/help");
  expect(screen.queryByText("Setup and users")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: /For sysadmins/ }));
  // The rows are in the page at once; the Collapse hides them from the accessibility tree while it opens.
  expect(screen.getByText("Setup and users").closest("a")?.getAttribute("href")).toBe("/help/setup-and-users");
  expect(screen.getByText("Health and logs")).toBeTruthy();
  closed.unmount();
  helpList(["admin"], "/help/health-and-logs");
  expect(screen.getByText("Setup and users")).toBeTruthy();
});

test("a press on For sysadmins does not come back after the open page leaves its group", async () => {
  show(
    <AccessProvider value={accessOf({ roles: ["admin"] })}>
      <Link to="/help/setup-and-users">enter</Link>
      <HelpNav />
    </AccessProvider>,
    "/help",
  );
  fireEvent.click(screen.getByRole("button", { name: /For sysadmins/ }));
  fireEvent.click(screen.getByText("enter"));
  await vi.waitFor(() => expect(screen.getByRole("link", { name: "Setup and users", hidden: true }).getAttribute("aria-current")).toBe("page"));
  fireEvent.click(screen.getByRole("link", { name: "Issues" }));
  await vi.waitFor(() => expect(screen.getByRole("link", { name: "Issues" }).getAttribute("aria-current")).toBe("page"));
  expect(screen.queryByText("Setup and users")).toBeNull();
});
