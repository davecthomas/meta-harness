import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import type { IssueProgress } from "../../api";
import { theme } from "../../theme";
import { leftUnfinished } from "./GoalFailures";
import { changed } from "../../data";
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
// The list starts folded under its count; open() unfolds it, as a person's click does.
const show = (status: string, issues = [STUCK, COPY, issue("github:o/r#3", {})], onChanged = () => {}) =>
  render(<MantineProvider theme={theme}><MemoryRouter><SetAsideIssues goalId="g-1" issues={offered(issues, status !== "paused")} readOnly={false} onChanged={onChanged} /></MemoryRouter></MantineProvider>);
const open = () => fireEvent.click(screen.getByRole("button", { name: /^Set aside/ }));

test("each issue set aside is listed with why, and a stopped task is tried again at once", async () => {
  const sent = serve();
  const changed = vi.fn();
  show("met", undefined, changed);
  expect(screen.getByText("Set aside (2)")).toBeTruthy();
  open();
  expect(screen.getByText("Every try failed.")).toBeTruthy();
  expect(screen.getByRole("link", { name: "Stuck one" }).getAttribute("href")).toBe("/tasks/t-1");
  fireEvent.click(screen.getByRole("button", { name: "Run again: Stuck one" }));
  await waitFor(() => expect(changed).toHaveBeenCalled());
  expect(sent).toEqual([{ url: "/v1/goals/g-1/set-aside/retry", body: { ref: "github:o/r#1" } }]);
});

test("an issue held for a person runs on one press: its row already says why", async () => {
  const sent = serve();
  show("met");
  open();
  expect(screen.getByText("It is the same work as #1.")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Run as written: Copied one" }));
  await waitFor(() => expect(sent).toEqual([{ url: "/v1/goals/g-1/set-aside/retry", body: { ref: "github:o/r#2" } }]));
  expect(screen.queryByRole("dialog")).toBeNull();
});

test("each button names what it does, by why its issue was set aside", () => {
  serve();
  show("active", [STUCK, COPY, LATE]);
  open();
  expect(screen.getAllByRole("button").slice(1).map((b) => b.textContent)).toEqual(["Run again", "Run as written", "Add to plan"]);
  expect(screen.queryByText("Try again")).toBeNull();
});

test("a refusal is shown, a paused goal offers no button, and a goal with nothing set aside shows nothing", async () => {
  serve(409, { detail: "It waits on another issue." });
  const { unmount } = show("active");
  open();
  fireEvent.click(screen.getByRole("button", { name: "Run again: Stuck one" }));
  expect(await screen.findByText(/It waits on another issue\./)).toBeTruthy();
  unmount();
  const paused = show("paused");
  open();
  expect(screen.getAllByRole("button").map((b) => b.textContent)).toEqual(["Set aside (2)"]);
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
  open();
  expect(screen.getByText("Left out of the plan. It drops a column.")).toBeTruthy();
  expect(screen.getByText("o/r's default branch still fails.")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Rerun checks" })).toBeTruthy();
});

test("the list starts folded under its count, and a click opens and closes it", () => {
  serve();
  show("active");
  const header = screen.getByRole("button", { name: "Set aside (2)" });
  expect(header.getAttribute("aria-expanded")).toBe("false");
  expect(screen.queryByRole("button", { name: "Run again: Stuck one" })).toBeNull();
  fireEvent.click(header);
  expect(header.getAttribute("aria-expanded")).toBe("true");
  expect(screen.getByRole("button", { name: "Run again: Stuck one" })).toBeTruthy();
  fireEvent.click(header);
  expect(header.getAttribute("aria-expanded")).toBe("false");
});

test("an issue set aside is not among the ones that need someone", () => {
  expect(leftUnfinished([STUCK, { ...STUCK, set_aside: null }])).toEqual([{ ...STUCK, set_aside: null }]);
});

test("a held issue's row says the planner's sentence, which names the button beside it, and the button keeps its whole label", () => {
  serve();
  const text = "This issue joined the goal after its plan was approved. Press Add to plan, or plan the goal again.";
  // The planner serves the hold's sentence at every voice.
  const wordings = new Proxy({}, { get: () => text }) as Record<string, string>;
  const said = { text, raw: "it joined the goal after its plan was approved (Run anyway)", kind: "held_after_plan", wordings, until: null, refs: [] };
  const old = { ...LATE, set_aside: "it joined the goal after its plan was approved, so the plan does not cover it. Add it to the plan as it is (Run anyway), or plan the goal again", held_said: said };
  show("active", [old]);
  open();
  expect(screen.getByText(/Press Add to plan, or plan the goal again\./)).toBeTruthy();
  expect(screen.queryByText(/Run anyway/)).toBeNull();
  const button = screen.getByRole("button", { name: "Add to plan: Late one" });
  expect(button.style.flexShrink).toBe("0");
});

test("what was left out is read once for a change, however often the page hands down its issues again", async () => {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    return Promise.resolve(new Response(JSON.stringify(url.endsWith("/left-out") ? { plan: [], bases: [] } : { needs: [], informs: [] }), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  const reads = () => asked.filter((url) => url === "/v1/goals/g-1/left-out").length;
  const part = (issues: IssueProgress[]) => <MantineProvider theme={theme}><MemoryRouter><SetAsideIssues goalId="g-1" issues={issues} readOnly={false} onChanged={() => {}} /></MemoryRouter></MantineProvider>;
  const { rerender } = render(part([STUCK, COPY]));
  await waitFor(() => expect(reads()).toBe(1));
  // The page reads its issues every few seconds: a new list each time, saying what the last one said.
  for (let n = 0; n < 5; n++) rerender(part([{ ...STUCK }, { ...COPY }]));
  await act(async () => {});
  expect(reads()).toBe(1);
  // An issue's task ends: the stream says the goal's issues changed, and the store reads it again.
  await act(() => changed({ kinds: ["issue", "task"], goal: "g-1" }));
  expect(reads()).toBe(2);
  // The goal changes with its issues as they were, as when its plan leaves one out.
  await act(() => changed({ kinds: ["plan"], goal: "g-1" }));
  expect(reads()).toBe(3);
  // Another goal's change leaves it alone.
  await act(() => changed({ kinds: ["goal", "issue", "plan"], goal: "g-2" }));
  expect(reads()).toBe(3);
});
