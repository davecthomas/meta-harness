// Created by the meta-harness in run t-62e6df5cc6d6:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import { changed } from "../../data";
import { TaskPage } from "./TaskPage";

afterEach(() => vi.unstubAllGlobals());

const REASON = "deploy failed on the merge commit";
const BASE = {
  id: "t", title: "Fix it", repo: "o/r", status: "failed", pr_url: null, external_ref: "github:o/r#7", depends_on: [], goal_id: null,
  status_reason: REASON, acceptance_checks: [], created_at: "2026-11-26T09:00:00Z", updated_at: "2026-11-26T10:00:00Z",
};
const standing = (over: object) => ({
  owner: "operator", situation: "failed", reason: REASON, ask: null, since: "2026-11-26T09:00:00Z", checked_at: "2026-11-26T10:00:00Z",
  attempts: 0, last_error: null, moves: ["retry", "cancel"], recommended: "retry", saw: "",
  diagnosis: { kind: "other:x", summary: "The task failed", cause: `Muxxy recorded: ${REASON}`, fix: "Retry it once the cause is fixed.", remedies: [], detail: REASON },
  ...over,
});

// task: what each read of the task answers, or a function that gives it. other: an answer of the test's own.
function open(task: object | (() => object), events: object[] = [], other: (url: string) => Promise<Response> | null = () => null) {
  vi.stubGlobal("EventSource", class { static CLOSED = 2; addEventListener() {} close() {} });
  vi.stubGlobal("fetch", (url: string) => {
    const own = other(url);
    if (own) return own;
    const body = url === "/v1/tasks/t" ? (typeof task === "function" ? task() : task) : url.startsWith("/v1/events") ? { events, latest_position: events.length } : { base: "", ticket: null, rounds: [], events: [] };
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/tasks/t"]}>
        <Routes><Route path="/tasks/:taskId" element={<TaskPage />} /></Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
}

const retries = () => screen.queryAllByRole("button", { name: /^Retry/ });
const times = (text: string) => (document.body.textContent ?? "").split(text).length - 1;

test("a failed task's page draws its reason once, and the text as written is one click away", async () => {
  // A reason the cleaning shortens, so its text as written says more than the sentence.
  const raw = `${REASON} at 0123456789abcdef`;
  open({ ...BASE, status_reason: raw, standing: standing({ recommended: null, reason: raw, said: { raw, voices: { manager: "Its deploy failed on the merge commit." }, refs: [] } }) });
  const panel = await screen.findByTestId("task-manager-panel");
  // Only a fold holds the text as written; nothing else on the page repeats it.
  const folded = screen.queryAllByTestId("said-details");
  expect(folded.every((d) => d.textContent?.includes(raw))).toBe(true);
  expect(times(raw)).toBe(folded.length);
  expect(within(panel).getByText(/Deploy failed on the merge commit\./)).toBeTruthy();
  fireEvent.click(within(panel).getByRole("button", { name: "See the text as written" }));
  await waitFor(() => expect(screen.getAllByTestId("said-details")).toHaveLength(folded.length + 1));
  expect(times(raw)).toBe(folded.length + 1);
  expect(screen.queryByText(/What to do/)).toBeNull();
  expect(retries()).toHaveLength(1);
});

test("a set-aside task's page draws at most one Retry", async () => {
  open({ ...BASE, standing: standing({ owner: "planner", situation: "set_aside", moves: ["retry", "cancel"], recommended: null }) });
  await screen.findByTestId("task-manager-panel");
  expect(retries()).toHaveLength(1);
});

test("a canceled task offered retry shows one Retry", async () => {
  open({ ...BASE, status: "canceled", standing: standing({ situation: "canceled", moves: ["retry"], recommended: null }) });
  await screen.findByTestId("task-manager-panel");
  expect(retries()).toHaveLength(1);
});

const cancels = () => screen.queryAllByRole("button", { name: /^Cancel (the )?task/ });

test("a task with no recommended move draws one Cancel, at the top of its page", async () => {
  open({ ...BASE, status: "running", status_reason: null, standing: standing({ owner: "workflow", situation: "working", moves: ["cancel"], recommended: null }) });
  await screen.findByTestId("task-manager-panel");
  expect(cancels().map((button) => button.textContent)).toEqual(["Cancel task"]);
});

test("a task the Task Manager asks about draws its Cancel once, among the panel's moves", async () => {
  const held = { owner: "supervisor", situation: "budget_hold_raise", moves: ["raise_task_budget", "end_task", "cancel"], recommended: "raise_task_budget" };
  open({ ...BASE, status: "running", status_reason: null, standing: standing(held) });
  await screen.findByTestId("task-manager-panel");
  expect(cancels().map((button) => button.textContent)).toEqual(["Cancel the task"]);
});

test("a task the Task Manager owns shows its card and no failure box", async () => {
  open({ ...BASE, standing: standing({ owner: "supervisor", situation: "failure_unread", moves: [], recommended: null }) });
  await screen.findByTestId("task-manager-panel");
  await waitFor(() => expect(screen.getByTestId("task-details")).toBeTruthy());
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.queryByText(/What to do/)).toBeNull();
  expect(retries()).toHaveLength(0);
});

test("a running task whose run has finished shows no Steer box and says what it waits for", async () => {
  const at = (position: number, event_type: string, payload: object) => ({ position, event_id: `e${position}`, event_type, time_utc: "2026-11-26T09:00:00Z", source: "s", actor: null, run_id: "t:run-1", task_id: "t", payload });
  open({ ...BASE, status: "running", pr_url: "https://github.com/o/r/pull/1", status_reason: "" }, [
    at(1, "run_prompt", { kind: "task", prompt: "x" }),
    at(2, "attempt_finished", { attempt: 1, decision: "finished", spent_usd: 0 }),
    at(3, "pull_request_checks", { state: "pending", failed: [] }),
  ]);
  const panel = await screen.findByTestId("between-runs");
  expect(panel.textContent).toContain("Checks running");
  expect(screen.queryByLabelText("Message to the agent")).toBeNull();
});

// An event of the task's run `run`, at a time early enough that a clock reads it as long ago.
const of = (run: string) => (position: number, event_type: string, payload: object) => ({ position, event_id: `e${position}`, event_type, time_utc: "2026-11-26T09:00:00Z", source: "s", actor: null, run_id: run, task_id: "t", payload });

test("a running task whose review run is going shows no Steer box: a message would not reach the agent doing the work", async () => {
  const [one, two] = [of("t:run-1"), of("t:run-2")];
  open({ ...BASE, status: "running", pr_url: "https://github.com/o/r/pull/1", status_reason: "" }, [
    one(1, "run_prompt", { kind: "task", run_id: "t:run-1", prompt: "x" }),
    one(2, "attempt_finished", { attempt: 1, decision: "finished", spent_usd: 0 }),
    two(3, "run_prompt", { kind: "review", run_id: "t:run-2", prompt: "x" }),
  ]);
  await screen.findByTestId("between-runs");
  expect(screen.queryByLabelText("Message to the agent")).toBeNull();
  expect(screen.getByLabelText("Question about the task")).toBeTruthy();
});

test("a running task with two attempts, one finished, still offers the Steer box", async () => {
  const [one, two] = [of("t:run-1"), of("t:run-2")];
  open({ ...BASE, status: "running", status_reason: "" }, [
    one(1, "run_prompt", { kind: "task", run_id: "t:run-1", prompt: "x" }),
    two(2, "run_prompt", { kind: "task", run_id: "t:run-2", prompt: "x" }),
    one(3, "attempt_finished", { attempt: 1, decision: "finished", spent_usd: 0 }),
  ]);
  await screen.findByLabelText("Message to the agent");
  expect(screen.queryByTestId("between-runs")).toBeNull();
});

test("a running task the Task Manager has not looked at yet reads as going on its timeline", async () => {
  open({ ...BASE, status: "running", status_reason: "", standing: null, ended: false }, [of("t:run-1")(1, "run_prompt", { kind: "task", run_id: "t:run-1", prompt: "x" })]);
  const totals = await screen.findByTestId("path-totals");
  expect(totals.textContent).toContain("from start to now");
});

test("a change to the task reads it again, and the page shows it", async () => {
  let status = "queued";
  open(() => ({ ...BASE, status, status_reason: null }));
  fireEvent.click(await screen.findByText("Show details"));
  await waitFor(() => expect(screen.getByTestId("task-details").textContent).toContain("Queued"));
  status = "running";
  await act(() => changed({ kinds: ["task"], task: "t" }));
  await waitFor(() => expect(screen.getByTestId("task-details").textContent).toContain("StatusWorking"));
});

test("Cancel task is busy from the press, and a refusal shows in its dialog", async () => {
  let refuse!: () => void;
  open({ ...BASE, status: "queued", status_reason: null, standing: standing({ situation: "queued", moves: ["cancel"], recommended: null }) }, [], (url) =>
    url === "/v1/tasks/t/cancel"
      ? new Promise<Response>((done) => (refuse = () => done(new Response(JSON.stringify({ detail: "The task has already started." }), { status: 409 }))))
      : null,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Cancel task" }));
  const dialog = await screen.findByRole("dialog");
  const confirm = within(dialog).getByRole("button", { name: "Cancel task" });
  fireEvent.click(confirm);
  // Busy in the same frame as the press: the dialog's own button spins, and its way out waits for the answer.
  expect(confirm.getAttribute("data-loading")).toBe("true");
  expect((within(dialog).getByRole("button", { name: "Keep the task" }) as HTMLButtonElement).disabled).toBe(true);
  refuse();
  const failed = await within(dialog).findByTestId("confirm-failed");
  expect(failed.textContent).toContain("The task has already started.");
  expect(failed.textContent).toContain("Nothing changed.");
});

// The server serves another user's task to a sysadmin with `mine` false and no move (tasks/service.py).
const working = { owner: "workflow", situation: "working", recommended: null };
const running = { ...BASE, status: "running", status_reason: null };

test("the owner's running task draws its Cancel and its question box", async () => {
  open({ ...running, mine: true, standing: standing({ ...working, moves: ["cancel"] }) });
  await screen.findByTestId("task-manager-panel");
  expect(cancels().map((button) => button.textContent)).toEqual(["Cancel task"]);
  expect(screen.getByLabelText("Question about the task")).toBeTruthy();
});

test("a running task its reader may not change draws none of its controls", async () => {
  open({ ...running, mine: false, standing: standing({ ...working, moves: [] }) });
  await screen.findByTestId("task-manager-panel");
  expect((await screen.findByTestId("read-only")).textContent).toMatch(/^Read only\. Only /);
  expect(cancels()).toHaveLength(0);
  expect(retries()).toHaveLength(0);
  expect(screen.queryByLabelText("Question about the task")).toBeNull();
  expect(screen.queryByLabelText("Message to the agent")).toBeNull();
});

const queued = { ...BASE, status: "queued", status_reason: null };

test("the owner's queued task offers its attempts to set", async () => {
  open({ ...queued, mine: true, standing: standing({ situation: "queued", moves: ["cancel"], recommended: null }) });
  expect((await screen.findAllByLabelText("Attempts at once")).length).toBeGreaterThan(0);
});

test("a queued task its reader may not change offers no attempts to set", async () => {
  open({ ...queued, mine: false, standing: standing({ situation: "queued", moves: [], recommended: null }) });
  await screen.findByTestId("task-manager-panel");
  expect(screen.queryAllByLabelText("Attempts at once")).toHaveLength(0);
  expect(cancels()).toHaveLength(0);
});
