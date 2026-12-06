import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import type { IssueProgress } from "../../api";
import { theme } from "../../theme";
import { leftUnfinished } from "./GoalFailures";
import { SetAsideIssues } from "./SetAside";

afterEach(() => vi.unstubAllGlobals());

const issue = (ref: string, fields: Partial<IssueProgress>): IssueProgress =>
  ({ ref, title: ref, repo: "o/r", state: "open", depends_on: [], refused_reason: null, task_id: null, task_status: null, task_status_reason: null, pr_url: null, pr_state: null, checks: null, ...fields }) as IssueProgress;
// set_aside_retry: the planner offers the button (planner/board.py) while the goal is active or met, and names it
// in set_aside_button (planner/actions.py).
const STUCK = issue("github:o/r#1", { title: "Stuck one", task_id: "t-1", task_status: "failed", set_aside: "every try failed", set_aside_retry: true, set_aside_button: "Run again" });
const COPY = issue("github:o/r#2", { title: "Copied one", held_reason: "a copy", set_aside: "it is the same work as #1", set_aside_retry: true, set_aside_button: "Run as written" });
const LATE = issue("github:o/r#4", { title: "Late one", held_reason: "it joined the goal after its plan was approved", set_aside: "it joined the goal after its plan was approved", set_aside_retry: true, set_aside_button: "Add to plan" });
const offered = (issues: IssueProgress[], retry: boolean) => issues.map((i) => ({ ...i, set_aside_retry: retry && !!i.set_aside }));

function serve(status = 200, body: unknown = { did: "retried it" }, left: unknown = { plan: [], bases: [] }) {
  const sent: { url: string; body: unknown }[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (init?.method === "POST") sent.push({ url, body: JSON.parse(String(init.body)) });
    const post = init?.method === "POST";
    return Promise.resolve(new Response(JSON.stringify(post ? body : url.endsWith("/left-out") ? left : { needs: [], goals: [], tasks: [], items: [] }), { status: post ? status : 200, headers: { "Content-Type": "application/json" } }));
  });
  return sent;
}
const show = (status: string, issues = [STUCK, COPY, issue("github:o/r#3", {})], onChanged = () => {}) =>
  render(<MantineProvider theme={theme}><MemoryRouter><SetAsideIssues goalId="g-1" issues={offered(issues, status !== "paused")} ended={status === "met"} onChanged={onChanged} /></MemoryRouter></MantineProvider>);

test("each issue set aside is listed with why, and a stopped task is tried again at once", async () => {
  const sent = serve();
  const changed = vi.fn();
  show("met", undefined, changed);
  expect(screen.getByText("Set aside (2)")).toBeTruthy();
  expect(screen.getByText("Every try failed.")).toBeTruthy();
  expect(screen.getByRole("link", { name: "Stuck one" }).getAttribute("href")).toBe("/tasks/t-1");
  fireEvent.click(screen.getByRole("button", { name: "Run again: Stuck one" }));
  await waitFor(() => expect(changed).toHaveBeenCalled());
  expect(sent).toEqual([{ url: "/v1/goals/g-1/set-aside/retry", body: { ref: "github:o/r#1" } }]);
});

test("an issue held for a person says why before it runs, and that it reopens the goal", async () => {
  const sent = serve();
  show("met");
  fireEvent.click(screen.getByRole("button", { name: "Run as written: Copied one" }));
  const dialog = within(await screen.findByRole("dialog"));
  expect(dialog.getByText(/It is the same work as #1\..*This reopens the goal\./)).toBeTruthy();
  expect(sent).toEqual([]);
  fireEvent.click(dialog.getByRole("button", { name: "Run it" }));
  await waitFor(() => expect(sent.length).toBe(1));
});

test("each button names what it does, by why its issue was set aside", () => {
  serve();
  show("active", [STUCK, COPY, LATE]);
  expect(screen.getAllByRole("button").map((b) => b.textContent)).toEqual(["Run again", "Run as written", "Add to plan"]);
  expect(screen.queryByText("Try again")).toBeNull();
});

test("a refusal is shown, a paused goal offers no button, and a goal with nothing set aside shows nothing", async () => {
  serve(409, { detail: "It waits on another issue." });
  const { unmount } = show("active");
  fireEvent.click(screen.getByRole("button", { name: "Run again: Stuck one" }));
  expect(await screen.findByText(/It waits on another issue\./)).toBeTruthy();
  unmount();
  const paused = show("paused");
  expect(screen.queryByRole("button")).toBeNull();
  paused.unmount();
  show("active", [issue("github:o/r#3", {})]);
  expect(screen.queryByTestId("set-aside")).toBeNull();
});

test("parts left out of the plan and a default branch that was not repaired are listed too", async () => {
  serve(200, {}, {
    plan: [{ name: "store", title: "Add the store", why: "it drops a column" }],
    bases: [{ what: "o/r's default branch still fails.", ref: "", action: "fix_base", rerun: true, link: "" }],
  });
  show("met", []);
  expect(await screen.findByText("Set aside (2)")).toBeTruthy();
  expect(screen.getByText("Left out of the plan. It drops a column.")).toBeTruthy();
  expect(screen.getByText("o/r's default branch still fails.")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Rerun checks" })).toBeTruthy();
});

test("an issue set aside is not among the ones that need someone", () => {
  expect(leftUnfinished([STUCK, { ...STUCK, set_aside: null }])).toEqual([{ ...STUCK, set_aside: null }]);
});
