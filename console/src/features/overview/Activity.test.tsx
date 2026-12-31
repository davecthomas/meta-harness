import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { accessOf, AccessProvider } from "../../access";
import { changed, forget, streamIs } from "../../data";
import { theme } from "../../theme";
import { Activity } from "./Activity";
import { ActiveUsers } from "./ActiveUsers";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
const at = "2026-12-12T15:20:00Z";
const pr = { kind: "pr", id: "https://github.com/o/r/pull/7", label: "o/r#7" };
const goal = { kind: "goal", id: "g-2", label: "Export" };
const task = { kind: "task", id: "t-1", label: "Add CSV" };
const issue = { kind: "issue", id: "github:o/r#4", label: "o/r#4", goal_id: "g-2" };
const internal = { kind: "issue", id: "mh:i-2", label: "i-2", goal_id: "g-2" };
const entry = { id: "e1", at, line: [pr, " merged."], context: [task, " · ", issue, " · ", goal] };
const feed = { items: [entry], more: false };
const totals = { open_goals: 3, open_prs: 2, created_prs: 1 };
const accounts = { count: 1, since: at, users: [{ user: "pat@example.com", last_at: at, ...totals }], totals };

afterEach(() => { forget(); vi.useRealTimers(); vi.unstubAllGlobals(); });

function draw(page: React.ReactNode) {
  render(<MantineProvider theme={theme}><MemoryRouter>{page}</MemoryRouter></MantineProvider>);
}

test("every mention links to its own destination, including groups, repeated refs and internal issues", async () => {
  const group = { id: "e2", at, line: ["Issues: ", issue, ", ", internal], context: [goal] };
  vi.stubGlobal("fetch", async () => json({ items: [entry, group], more: false }));
  draw(<Activity />);
  const [merge, split] = await screen.findAllByRole("listitem");
  expect(within(merge).getAllByRole("link").map((a) => a.getAttribute("href"))).toEqual([
    pr.id, "/tasks/t-1", "https://github.com/o/r/issues/4", "/goals/g-2",
  ]);
  expect(within(split).getAllByRole("link").map((a) => a.getAttribute("href"))).toEqual([
    "https://github.com/o/r/issues/4", "/goals/g-2?tab=work&issue=mh%3Ai-2", "/goals/g-2",
  ]);
  expect(merge.querySelector("time")?.dateTime).toBe(at);
  expect(merge.textContent).not.toContain(at);
});

test("earlier activity replaces the prefix, and a replay on reconnect never doubles an entry", async () => {
  const earlier = { ...entry, id: "e0", line: ["Earlier activity"] };
  vi.stubGlobal("fetch", async (url: string) => json(url.endsWith("limit=20") ? { ...feed, more: true } : { items: [entry, earlier], more: false }));
  draw(<Activity />);
  fireEvent.click(await screen.findByRole("button", { name: "Show earlier activity" }));
  await screen.findByText("Earlier activity");
  act(() => streamIs(false));
  act(() => streamIs(true));
  await act(() => changed([{ kinds: ["task"], task: "t-1" }, { kinds: ["task"], task: "t-1" }]));
  expect(screen.getAllByRole("listitem")).toHaveLength(2);
  expect(screen.getAllByText("o/r#7")).toHaveLength(1);
  expect(screen.queryByText("Show earlier activity")).toBeNull();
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

test("a private work notice refreshes the admin totals and unknown is not zero", async () => {
  const fetch = vi.fn(async () => json(accounts));
  vi.stubGlobal("fetch", fetch);
  draw(<ActiveUsers />);
  await screen.findByText("Active users · 1");
  expect(screen.getByRole("link", { name: "View user activity" }).getAttribute("href")).toBe("/sysadmin/users?tab=activity");
  expect(screen.getAllByRole("row")[1].textContent).toContain("pat@example.com");
  expect(within(screen.getAllByRole("row")[2]).getAllByRole("cell").map((td) => td.textContent)).toEqual(["Active users total", "3", "2", "1"]);
  fetch.mockImplementation(async () => json({ ...accounts, users: [{ ...accounts.users[0], created_prs: null }], totals: { ...totals, created_prs: null } }));
  await act(() => changed({ kinds: ["user_activity"] }));
  expect(screen.getAllByText("Unknown")).toHaveLength(2);
  expect(fetch).toHaveBeenCalledTimes(2);
});

test("the shared clock drops quiet accounts and activity without another event", async () => {
  vi.useFakeTimers();
  let expired = false;
  vi.stubGlobal("fetch", async (url: string) => {
    if (url === "/v1/sysadmin/users/activity?window=24h") return json(expired ? { ...accounts, count: 0, users: [] } : accounts);
    return json(expired ? { items: [], more: false } : feed);
  });
  draw(<><ActiveUsers /><Activity /></>);
  await act(() => vi.advanceTimersByTimeAsync(10));
  expect(screen.getByText(pr.label)).toBeTruthy();
  expect(screen.getByText("Active users · 1")).toBeTruthy();
  expired = true;
  await act(() => vi.advanceTimersByTimeAsync(60_000));
  expect(screen.getByText("Active users · 0")).toBeTruthy();
  expect(screen.getByText("No activity in the last 24 hours.")).toBeTruthy();
});
