import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { IconUsers } from "@tabler/icons-react";
import { afterEach, expect, test, vi } from "vitest";
import { GoalHistory, SystemHealthGoals } from "../features/goals/GoalHistory";
import { AdminProvider } from "./Role";
import { TaskHistory } from "../features/tasks/TaskHistory";
import { forgetNeeds } from "../features/overview/needsYou";
import { AdminMenu } from "./AdminMenu";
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

test("the goal whose page is open starts open", async () => {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    if (url.startsWith("/v1/goals")) return respond({ goals: [goal("g-1", "Console UX", "active")], total: 1 });
    if (url.includes("goal_id=g-1")) return respond({ tasks: [], total: 0 });
    return respond({ detail: "not stubbed" }, 404);
  });
  show(<GoalHistory />, "/goals/g-1");

  // Open: its task list was asked for. An empty list draws nothing: no line saying it is empty.
  await vi.waitFor(() => expect(asked.some((url) => url.includes("goal_id=g-1"))).toBe(true));
  expect(screen.queryByText("No tasks yet.")).toBeNull();
});

test("tasks list the ones still going, and past ones a page at a time", async () => {
  vi.stubGlobal("fetch", (url: string) => {
    const offset = new URL(url, "http://x").searchParams;
    if (offset.get("status")?.startsWith("running")) return respond({ tasks: [task("t-1", "Running one", "running")], total: 1 });
    const limit = Number(offset.get("limit"));
    const all = Array.from({ length: 60 }, (_, i) => task(`t-p${i}`, `Done ${i}`, "closed"));
    return respond({ tasks: all.slice(0, limit), total: all.length });
  });
  show(<TaskHistory />);

  expect(await screen.findByRole("link", { name: /Running one/ })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Past tasks" }));
  expect(await screen.findByRole("link", { name: /Done 49/ })).toBeTruthy();
  expect(screen.queryByRole("link", { name: /Done 50/ })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Show more (10 left)" }));
  expect(await screen.findByRole("link", { name: /Done 59/ })).toBeTruthy();
});

test("a list that could not be read says why and what to do", async () => {
  vi.stubGlobal("fetch", () => respond({ detail: "the planner did not answer" }, 503));
  show(<GoalHistory />);

  expect(await screen.findByText(/Could not read the goals: .*reload to try now/)).toBeTruthy();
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

  show(<TaskHistory />);
  expect(await screen.findByRole("link", { name: /Working 9/ })).toBeTruthy();
  expect(screen.queryByRole("link", { name: /Working 10/ })).toBeNull();
  expect(screen.getByRole("link", { name: "All 13 in progress" }).getAttribute("href")).toBe("/tasks");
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

  const system = show(<AdminProvider value><SystemHealthGoals /></AdminProvider>, "/goals/g-fix");
  expect((await screen.findByRole("link", { name: /Fix the sweep/ })).getAttribute("href")).toBe("/goals/g-fix");
  expect(screen.queryByRole("link", { name: /Console UX/ })).toBeNull();
  // Its tasks are under it, as under any goal.
  expect((await screen.findByRole("link", { name: /Mend it/ })).getAttribute("href")).toBe("/tasks/t-fix");
  system.unmount();

  // The Tasks list leaves a System health goal's tasks to that section.
  show(<AdminProvider value><TaskHistory /></AdminProvider>);
  expect(await screen.findByRole("link", { name: /Draw it/ })).toBeTruthy();
  await vi.waitFor(() => expect(screen.queryByRole("link", { name: /Mend it/ })).toBeNull());
});
