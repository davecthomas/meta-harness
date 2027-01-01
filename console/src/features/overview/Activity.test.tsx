import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { accessOf, AccessProvider } from "../../access";
import { changed, forget, streamIs } from "../../data";
import { theme } from "../../theme";
import { fakeTime, pass } from "../../testClock";
import { Activity } from "./Activity";
import { ActiveUsers } from "./ActiveUsers";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
// Ten minutes ago: the page shows the last 24 hours.
const MINUTE = 60_000;
const at = new Date(Date.now() - 10 * MINUTE).toISOString();
const pr = { kind: "pr", id: "https://github.com/o/r/pull/7", label: "o/r#7" };
const goal = { kind: "goal", id: "g-2", label: "Export" };
const task = { kind: "task", id: "t-1", label: "Add CSV" };
const issue = { kind: "issue", id: "github:o/r#4", label: "o/r#4", goal_id: "g-2" };
const internal = { kind: "issue", id: "mh:i-2", label: "i-2", goal_id: "g-2" };
const entry = { id: "e1", at, action: "merged", line: [pr, " merged."], context: [task, " · ", issue, " · ", goal] };
const feed = { items: [entry], more: false };
const totals = { open_goals: 3, open_prs: 2, created_prs: 1 };
const accounts = { count: 1, since: at, users: [{ user: "pat@example.com", last_at: at, ...totals }], totals };

afterEach(() => { forget(); vi.unstubAllGlobals(); });

function draw(page: React.ReactNode) {
  return render(<MantineProvider theme={theme}><MemoryRouter>{page}</MemoryRouter></MantineProvider>);
}

test("every mention links to its own destination, including groups, repeated refs and internal issues", async () => {
  const group = { id: "e2", at, action: "issue_split", line: ["Issues: ", issue, ", ", internal], context: [goal] };
  vi.stubGlobal("fetch", async () => json({ items: [entry, group], more: false }));
  draw(<Activity />);
  const [merge, split] = await screen.findAllByRole("listitem");
  expect(merge.querySelector("svg.tabler-icon-git-merge")?.getAttribute("aria-hidden")).toBe("true");
  expect(split.querySelector("svg.tabler-icon-arrows-split")).toBeTruthy();
  expect(within(merge).getAllByRole("link").map((a) => a.getAttribute("href"))).toEqual([
    pr.id, "/tasks/t-1", "https://github.com/o/r/issues/4", "/goals/g-2",
  ]);
  expect(within(split).getAllByRole("link").map((a) => a.getAttribute("href"))).toEqual([
    "https://github.com/o/r/issues/4", "/goals/g-2?tab=work&issue=mh%3Ai-2", "/goals/g-2",
  ]);
  expect(merge.querySelector("time")?.dateTime).toBe(at);
  expect(merge.textContent).not.toContain(at);
});

test("a hold, a stuck issue and each change after it have a mark of their own", async () => {
  const marks = { issue_held: "player-pause", issue_released: "player-play", issue_stuck: "alert-triangle", issue_planned_again: "refresh", issue_unstuck: "player-play" };
  const items = Object.keys(marks).map((action) => ({ id: action, at, action, line: [issue, " changed."], context: [goal] }));
  vi.stubGlobal("fetch", async () => json({ items, more: false }));
  draw(<Activity />);
  const drawn = (await screen.findAllByRole("listitem")).map((row) => row.querySelector("svg.tabler-icon")?.getAttribute("class"));
  Object.values(marks).forEach((mark, at) => expect(drawn[at]).toContain(`tabler-icon-${mark}`));
});

test("only the newest ten entries are requested, and a replay on reconnect never doubles an entry", async () => {
  const fetch = vi.fn(async (_url: string) => json({ ...feed, more: true }));
  vi.stubGlobal("fetch", fetch);
  draw(<Activity />);
  await screen.findByText(pr.label);
  expect(fetch.mock.calls[0][0]).toBe("/v1/overview/activity?limit=10");
  act(() => streamIs(false));
  act(() => streamIs(true));
  await act(() => changed([{ kinds: ["task"], task: "t-1" }, { kinds: ["task"], task: "t-1" }]));
  expect(screen.getAllByRole("listitem")).toHaveLength(1);
  expect(screen.getAllByText("o/r#7")).toHaveLength(1);
  expect(screen.queryByText("Show earlier activity")).toBeNull();
});

test("Activity remembers a collapsed section and reopens with the task's historical action", async () => {
  vi.stubGlobal("fetch", async () => json({ items: [{ ...entry, action: "run", line: [task, " started."], context: [goal] }] }));
  const first = draw(<Activity />);
  await screen.findByText(task.label);
  fireEvent.click(screen.getByRole("button", { name: "Activity", expanded: true }));
  first.unmount();
  draw(<Activity />);
  fireEvent.click(screen.getByRole("button", { name: "Activity", expanded: false }));
  expect((await screen.findByRole("listitem")).querySelector("svg.tabler-icon-player-play")).toBeTruthy();
});

test("a failed refresh marks the last activity as stale and never claims there was none", async () => {
  let failed = false;
  vi.stubGlobal("fetch", async () => failed ? json({ detail: "Read failed" }, 400) : json(feed));
  draw(<Activity />);
  await screen.findByText(pr.label);
  failed = true;
  await act(() => changed({ kinds: ["task"] }));
  expect(screen.getByRole("alert").textContent).toContain("out of date");
  expect(screen.getByText(pr.label)).toBeTruthy();
  expect(screen.queryByText(/^No activity/)).toBeNull();
});

test("an account without user_activity does not ask for the summary", () => {
  const fetch = vi.fn();
  vi.stubGlobal("fetch", fetch);
  draw(<AccessProvider value={accessOf({ areas: { users: "read" } })}><ActiveUsers /></AccessProvider>);
  expect(screen.queryByText(/Active users/)).toBeNull();
  expect(fetch).not.toHaveBeenCalled();
});

test("a private work notice keeps confirmed counts and clears gaps after recovery", async () => {
  const fetch = vi.fn(async () => json(accounts));
  vi.stubGlobal("fetch", fetch);
  draw(<ActiveUsers />);
  await screen.findByText("Active users · 1");
  expect(screen.getByRole("link", { name: "View user activity" }).getAttribute("href")).toBe("/sysadmin/users?tab=activity");
  expect(screen.getAllByRole("row")[1].textContent).toContain("pat@example.com");
  expect(within(screen.getAllByRole("row")[2]).getAllByRole("cell").map((td) => td.textContent)).toEqual(["Active users total", "3", "2", "1"]);
  const partial = { ...totals, unverified_created: 2 };
  fetch.mockImplementation(async () => json({ ...accounts, users: [{ ...accounts.users[0], ...partial }], totals: partial }));
  await act(() => changed({ kinds: ["user_activity"] }));
  expect(screen.getAllByText("1 confirmed")).toHaveLength(2);
  expect(screen.getAllByText("2 unverified")).toHaveLength(2);
  const complete = { ...totals, created_prs: 3 };
  fetch.mockImplementation(async () => json({ ...accounts, users: [{ ...accounts.users[0], ...complete }], totals: complete }));
  await act(() => changed({ kinds: ["user_activity"] }));
  expect(screen.queryByText(/unverified/)).toBeNull();
  expect(within(screen.getAllByRole("row")[2]).getAllByRole("cell").map((td) => td.textContent)).toEqual(["Active users total", "3", "2", "3"]);
  expect(fetch).toHaveBeenCalledTimes(3);
});

test("a planner from before recovery cannot turn missing records into zero", async () => {
  vi.stubGlobal("fetch", async () => json({ ...accounts, totals: { ...totals, created_prs: null } }));
  draw(<ActiveUsers />);
  expect(await screen.findByText("Count unavailable")).toBeTruthy();
});

test("activity leaves the list as it turns a day old, with no read and no event", async () => {
  fakeTime(at);
  const older = { ...entry, id: "e0", at: new Date(Date.parse(at) - 30 * MINUTE).toISOString(), line: [task, " started."] };
  const fetch = vi.fn(async () => json({ items: [entry, older] }));
  vi.stubGlobal("fetch", fetch);
  draw(<Activity />);
  expect(await screen.findAllByRole("listitem")).toHaveLength(2);

  await pass((24 * 60 - 20) * MINUTE);
  expect(screen.getAllByRole("listitem")).toHaveLength(1);
  expect(screen.getByText(pr.label)).toBeTruthy();

  await pass(25 * MINUTE);
  expect(screen.queryByRole("listitem")).toBeNull();
  expect(screen.getByText("No activity in the last 24 hours.")).toBeTruthy();
  expect(fetch).toHaveBeenCalledTimes(1);
});

test("a quiet account leaves Active users without an event, since only the planner counts the last 24 hours", async () => {
  fakeTime();
  let expired = false;
  vi.stubGlobal("fetch", async () => json(expired ? { ...accounts, count: 0, users: [] } : accounts));
  draw(<ActiveUsers />);
  await screen.findByText("Active users · 1");
  expired = true;
  await pass(MINUTE);
  expect(screen.getByText("Active users · 0")).toBeTruthy();
});
