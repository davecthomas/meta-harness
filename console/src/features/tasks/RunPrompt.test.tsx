import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import type { MhEvent } from "../../api";
import { Terminal } from "../../components/Terminal";
import { describe, type Line } from "../../terminal";
import { theme } from "../../theme";
import { Timeline, entries } from "./Timeline";
import { TaskPage } from "./TaskPage";
import { merge } from "./useTaskLog";
import { timeWithSeconds } from "../../display";

// Each terminal line's stamp: the events' time in the viewer's own time zone.
const AT = timeWithSeconds("2026-11-10T10:00:00Z");

afterEach(() => vi.unstubAllGlobals());

let n = 0;
const ev = (event_type: string, payload: Record<string, unknown>, run_id = "t:run-1"): MhEvent => ({
  position: ++n, event_id: String(n), event_type, time_utc: "2026-11-10T10:00:00Z", source: "run", actor: null, run_id, task_id: "t", payload,
});

const PROMPT = "You are working in owner/repo.\n\nFix the bug in app.py.\n\nAcceptance checks:\n- pytest -q";
const EVENTS = [
  ev("run_prompt", { run_id: "t:run-1", kind: "task", template: "repo-task-v1", prompt: PROMPT }),
  ev("turn_started", { turn: 1 }),
  ev("turn_finished", { turn: 1, text: "Fixed it." }),
  ev("run_finished", { status: "FINISHED", end_reason: "done" }),
  ev("run_prompt", { run_id: "t:run-2", kind: "review", template: "review-v1", prompt: "Review the pull request." }, "t:run-2"),
  ev("turn_started", { turn: 1 }, "t:run-2"),
];

test("each run's prompt heads its run on the timeline, before its turns", () => {
  const list = entries(EVENTS);
  expect(list.map((e) => e.kind)).toEqual(["prompt", "turn", "status", "prompt", "turn"]);
  expect(list[0]).toMatchObject({ kind: "prompt", template: "repo-task-v1", prompt: PROMPT, runKind: "task" });
  expect(list[3]).toMatchObject({ template: "review-v1", runKind: "review" });
});

test("a run started before prompts were recorded shows no prompt", () => {
  const list = entries([ev("turn_started", { turn: 1 }), ev("run_finished", { status: "FINISHED" })]);
  expect(list.some((e) => e.kind === "prompt")).toBe(false);
});

test("the timeline's Prompt item opens to the full prompt", () => {
  render(
    <MantineProvider theme={theme}>
      <Timeline events={EVENTS.slice(0, 4)} />
    </MantineProvider>,
  );
  const item = screen.getByTestId("prompt");
  expect(item.textContent).toContain("Prompt");
  expect(item.textContent).toContain("repo-task-v1");
  const toggle = item.querySelector("button")!;
  expect(toggle.getAttribute("aria-expanded")).toBe("false");
  fireEvent.click(toggle);
  expect(toggle.getAttribute("aria-expanded")).toBe("true");
  expect(item.textContent).toContain("Fix the bug in app.py.");
});

test("merging events keeps each once, in position order", () => {
  const [a, b, c] = EVENTS;
  expect(merge([b, c], [a, b]).map((e) => e.position)).toEqual([a.position, b.position, c.position]);
  const held = [a, b];
  expect(merge(held, [b])).toBe(held);
});

const TASK = {
  id: "t", title: "Fix the bug", repo: "o/r", status: "running", pr_url: null, external_ref: "github:o/r#1", status_reason: null,
  acceptance_checks: ["pytest -q"], created_at: "2026-11-10T09:00:00Z", updated_at: "2026-11-10T10:00:00Z",
};

// Serves the task page with run-2's events alone as the first page; run-1's prompt is only found by
// asking for every run_prompt. Returns the URLs asked for.
function serveNewestOnly(status = "running"): string[] {
  const newest = EVENTS.slice(4);
  const asked: string[] = [];
  vi.stubGlobal("EventSource", class { static CLOSED = 2; addEventListener() {} close() {} });
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    // As the Task API serves the task: whether it has ended is the server's to say.
    const body = url === "/v1/tasks/t" ? { ...TASK, status, ended: status === "closed" }
      : url.includes("event_type=run_prompt") ? { events: EVENTS.filter((e) => e.event_type === "run_prompt"), next_position: 99 }
      : url.startsWith("/v1/events") ? { events: newest, latest_position: newest.at(-1)!.position }
      : { base: "", ticket: null };
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  return asked;
}

function renderTaskPage(path: string) {
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={[path]}>
        <Routes><Route path="/tasks/:taskId" element={<TaskPage />} /></Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
}

test("the task page shows an older run's prompt the first page of events does not reach", async () => {
  const asked = serveNewestOnly();
  renderTaskPage("/tasks/t?run=t:run-1&tab=timeline");

  await waitFor(() => expect(screen.getAllByTestId("prompt")).toHaveLength(1));
  expect(screen.getByTestId("prompt").textContent).toContain("repo-task-v1");
  expect(asked.some((u) => u.includes("task_id=t") && u.includes("event_type=run_prompt"))).toBe(true);

  // The run's Terminal opens on the same prompt, though none of its other lines were loaded.
  fireEvent.click(screen.getByText("Terminal"));
  const log = await screen.findByRole("log");
  await waitFor(() => expect(log.textContent).toContain("prompt (repo-task-v1)"));
  expect(log.querySelector("details pre")!.textContent).toBe(PROMPT);
  expect(log.textContent).not.toContain("review-v1");
});

test("the task page's Terminal merges an older prompt in position order, each prompt once", async () => {
  serveNewestOnly();
  renderTaskPage("/tasks/t");

  // The page opens on the task's path; a prompt shows there once its run's step is picked.
  await screen.findByTestId("task-path");
  fireEvent.click(screen.getByText("Terminal"));
  const log = await screen.findByRole("log");
  await waitFor(() => expect(log.textContent).toContain("prompt (repo-task-v1)"));
  // run-1's prompt, read with every prompt, sits above run-2's, which came in both reads but shows once.
  const summaries = [...log.querySelectorAll("summary")].map((s) => s.textContent);
  expect(summaries).toEqual([`${AT} prompt (repo-task-v1)`, `${AT} prompt (review-v1)`]);
  expect([...log.children].map((c) => c.textContent).at(-1)).toContain("turn 1");
});

test("an ended task's header counts the turns and runs the whole-task read brings in", async () => {
  const newest = EVENTS.slice(4);
  vi.stubGlobal("EventSource", class { static CLOSED = 2; addEventListener() {} close() {} });
  vi.stubGlobal("fetch", (url: string) => {
    const body = url === "/v1/tasks/t" ? { ...TASK, status: "closed" }
      : url.includes("event_type=run_prompt") ? { events: EVENTS.filter((e) => ["run_prompt", "turn_started"].includes(e.event_type)), next_position: 99 }
      : url.startsWith("/v1/events") ? { events: newest, latest_position: newest.at(-1)!.position }
      : { base: "", ticket: null };
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  renderTaskPage("/tasks/t");
  fireEvent.click(await screen.findByText("Show details"));
  // The first page holds one turn of one run; the older run's turn arrives through the whole-task read.
  await waitFor(() => expect(screen.getByTestId("task-turns").textContent).toBe("2 turns in 2 runs"));
});

async function openTerminal(status: string) {
  serveNewestOnly(status);
  renderTaskPage("/tasks/t");
  await screen.findByTestId("task-path");
  fireEvent.click(screen.getByText("Terminal"));
  await screen.findByRole("log");
}

const RECORD = "This is the output of the task's past runs";

test("a closed task's Terminal says its output is the record of its runs, with no live badge", async () => {
  await openTerminal("closed");
  expect(screen.getByText(RECORD)).toBeTruthy();
  expect(screen.queryByText("live")).toBeNull();
  expect(screen.queryByText("connecting")).toBeNull();
});

test("a queued task's Terminal shows no live badge", async () => {
  await openTerminal("queued");
  expect(screen.queryByText("live")).toBeNull();
  expect(screen.queryByText("connecting")).toBeNull();
});

test("a running task's Terminal still shows the stream badge", async () => {
  await openTerminal("running");
  expect(screen.queryByText(RECORD)).toBeNull();
  expect(screen.getByText("connecting")).toBeTruthy();
});

test("the terminal shows each run's prompt expanded, and collapses it to one line", () => {
  window.localStorage.clear();
  const lines = EVENTS.map(describe).filter((l): l is Line => l !== null);
  render(<Terminal lines={lines} />);
  const summary = screen.getByText(`${AT} prompt (repo-task-v1)`);
  const details = summary.closest("details")!;
  expect(details.open).toBe(true);
  expect(details.querySelector("pre")!.textContent).toBe(PROMPT);
  fireEvent.click(summary);
  expect(details.open).toBe(false);
  // The review run's prompt is its own, and stays expanded.
  expect(screen.getByText(`${AT} prompt (review-v1)`).closest("details")!.open).toBe(true);
  window.localStorage.clear();
});

test("the task's facts are folded behind a line that links its goal, and stay open once opened", async () => {
  window.localStorage.clear();
  serveNewestOnly();
  vi.stubGlobal("fetch", ((inner) => (url: string) =>
    url === "/v1/tasks/t"
      ? Promise.resolve(new Response(JSON.stringify({ ...TASK, goal_id: "g-1" }), { status: 200 }))
      : url === "/v1/goals/g-1"
        ? Promise.resolve(new Response(JSON.stringify({ id: "g-1", title: "Fix the console's bugs", statement: "" }), { status: 200 }))
        : inner(url))(globalThis.fetch as (url: string) => Promise<Response>));
  renderTaskPage("/tasks/t");

  const summary = await screen.findByTestId("task-details-summary");
  await waitFor(() => expect(summary.textContent).toBe("Goal: Fix the console's bugs"));
  expect(within(summary).getByRole("link").getAttribute("href")).toBe("/goals/g-1");
  // Folded: the table's rows are not on the page, and the timeline is.
  expect(screen.queryByText("Acceptance checks")).toBeNull();
  expect(await screen.findByTestId("task-path")).toBeTruthy();
  expect(screen.getByTestId("path-elapsed")).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "Show details" }));
  expect(screen.getByText("Acceptance checks")).toBeTruthy();
  expect(screen.getByText("Turns and spend")).toBeTruthy();
  cleanup();

  // The next task page opens with them shown, since this browser left them open.
  renderTaskPage("/tasks/t");
  expect(await screen.findByRole("button", { name: "Hide details" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Hide details" }));
  expect(screen.queryByText("Acceptance checks")).toBeNull();
  window.localStorage.clear();
});
