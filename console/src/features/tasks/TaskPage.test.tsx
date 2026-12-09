// Created by the meta-harness in run t-62e6df5cc6d6:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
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

function open(task: object, events: object[] = []) {
  vi.stubGlobal("EventSource", class { static CLOSED = 2; addEventListener() {} close() {} });
  vi.stubGlobal("fetch", (url: string) => {
    const body = url === "/v1/tasks/t" ? task : url.startsWith("/v1/events") ? { events, latest_position: events.length } : { base: "", ticket: null, rounds: [], events: [] };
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

test("a failed task's page draws its reason once, and Details holds the text as written", async () => {
  open({ ...BASE, standing: standing({ recommended: null, said: { raw: REASON, voices: { manager: "Its deploy failed on the merge commit." }, refs: [] } }) });
  await screen.findByTestId("task-manager-panel");
  // The folded Details hold the text as written; nothing else on the page repeats it.
  const details = screen.getAllByTestId("said-details");
  expect(details.length).toBeGreaterThan(0);
  expect(details.every((d) => d.textContent?.includes(REASON))).toBe(true);
  expect(times(REASON)).toBe(details.length);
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
