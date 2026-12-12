import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { api, type Task } from "../../api";
import { useData } from "../../data";
import { theme } from "../../theme";
import { fakeTime, pass } from "../../testClock";
import { MANAGER_CLAIM_MS } from "./api";
import { describe, TaskActions } from "./TaskActions";
import { TaskManagerPanel } from "./TaskManagerPanel";
import PANEL from "../../../../tests/panel_cases.json";

afterEach(() => vi.unstubAllGlobals());

// The served standing decides the buttons (moves.served): the moves a person is offered now.
const yours = (situation: string, moves: string[]) => ({ owner: "operator", situation, moves, recommended: moves[0] });
const TASK = { id: "t-1", title: "Fix it", status: "review_unresolved", pr_url: "https://github.com/o/r/pull/7", max_usd: "10.00", standing: yours("review_unresolved", ["retry", "merge_as_is", "start_over", "cancel"]) } as unknown as Task;
const READY = { ...TASK, status: "ready", standing: yours("ready", ["merge"]) } as unknown as Task;

function show(task: Task, merged = false) {
  const asked: { url: string; body: any }[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    asked.push({ url, body: init?.body ? JSON.parse(String(init.body)) : null });
    return Promise.resolve(new Response(JSON.stringify({ ...task, status: "queued" }), { status: 202, headers: { "Content-Type": "application/json" } }));
  });
  render(
    <MantineProvider theme={theme}>
      <TaskActions task={task} merged={merged} />
    </MantineProvider>,
  );
  return { asked };
}

test("an unresolved task offers Merge, and leaves Retry and Cancel to the Task Manager's moves", () => {
  show(TASK);
  expect(screen.getByRole("button", { name: "Merge" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: /Retry|Cancel task|Clear|Mark done/ })).toBeNull();
});

test("Merge asks for the merge", async () => {
  const { asked } = show(READY);
  // Merge asks first, saying what it does, and merges only from its dialog.
  fireEvent.click(screen.getByRole("button", { name: "Merge" }));
  const dialog = within(await screen.findByRole("dialog"));
  expect(dialog.getByText(/cannot be undone from here/)).toBeTruthy();
  expect(asked).toHaveLength(0);
  fireEvent.click(dialog.getByRole("button", { name: "Merge" }));
  await waitFor(() => expect(asked).toHaveLength(1));
  expect(asked[0].url).toBe("/v1/tasks/t-1/merge");
});

test("a task whose pull request merged offers nothing: Muxxy records its end itself", () => {
  show(READY, true);
  expect(screen.queryByRole("button", { name: /Mark done|Merge|Cancel task/ })).toBeNull();
});

test("each action's description says what happens to the task and to the pull request", () => {
  expect(describe("cancel", TASK)).toContain("stays open on GitHub");
  expect(describe("merge", TASK)).toContain("merge queue");
  expect(describe("done", TASK)).toContain("closed");
});

const FAILED = { ...TASK, status: "failed", pr_url: null, standing: yours("failed", ["retry"]) } as unknown as Task;
const SAYS = "The Task Manager is retrying this task.";
const NOT = "The Task Manager did not retry this task within 2 minutes, so it is up to you now.";

function failed(retry: object | undefined) {
  return show({ ...FAILED, retry } as Task);
}

test("a failed task draws no Retry of its own, whatever its retry rule says", () => {
  failed({ coming: false, says: "", until: null, reason: "" });
  expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  expect(screen.queryByText(SAYS)).toBeNull();
});

test("while the Task Manager retries, its line shows", () => {
  failed({ coming: true, says: SAYS, until: new Date(Date.now() + 60_000).toISOString(), reason: "" });
  expect(screen.getByText(SAYS)).toBeTruthy();
});

test("after a retry that never happens, the line goes: the Task Manager's panel says why, beside Retry", () => {
  failed({ coming: false, says: "", until: null, reason: NOT });
  expect(screen.queryByText(NOT)).toBeNull();
  expect(screen.queryByText(SAYS)).toBeNull();
});

// The task's page as far as its retry goes: its line, and the Task Manager's panel with Retry. It shows the task as
// the store holds it.
function Page({ first }: { first: Task }) {
  const task = useData(api.task(first.id)).data ?? first;
  return (
    <MemoryRouter>
      <TaskActions task={task} merged={false} />
      <TaskManagerPanel task={task} status={task.status} />
    </MemoryRouter>
  );
}

// The served sentence for a claim that ran out: the same words at every level (moves.served, said.fixed).
const fixed = (text: string) => ({ text, raw: "", raw_by: "muxxy", kind: null, wordings: { "casual.low": text }, until: null, refs: [] });

test("while the Task Manager retries, the store reads the task on a pace, and the reason comes once its 2 minutes end", async () => {
  // On a fake clock: a real one made this pass or fail by how busy the machine was (main, 2026-12-02).
  fakeTime("2026-12-11T10:00:00Z");
  const until = "2026-12-11T10:01:00Z";
  const record = { situation: "retry_due", since: "2026-12-11T09:55:00Z", checked_at: "2026-12-11T09:59:00Z", attempts: 0 };
  const mine = { ...record, owner: "supervisor", reason: "it failed outside", moves: [], recommended: null, panel: { opening: PANEL.opens.supervisor, said: fixed("Muxxy retries it now.") } };
  const coming = { ...FAILED, standing: mine, retry: { coming: true, says: SAYS, until, reason: "" } } as unknown as Task;
  // Once the 2 minutes end with no retry, the Task API serves the task as the person's, with Retry and the reason
  // as the panel's sentence (moves.has_it), and the reason once.
  const yours = { ...record, owner: "operator", reason: NOT, claim_passed: "retry", moves: ["retry"], recommended: "retry", panel: { opening: PANEL.opens.operator, said: fixed(NOT) } };
  const late = { ...FAILED, standing: yours, retry: { coming: false, says: "", until: null, reason: NOT } } as unknown as Task;
  const urls: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    urls.push(url);
    const body = Date.now() < Date.parse(until) ? coming : late;
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  render(
    <MantineProvider theme={theme}>
      <Page first={coming} />
    </MantineProvider>,
  );
  expect(screen.getByText(SAYS)).toBeTruthy();
  await pass(59_000);
  expect(screen.getByText(SAYS)).toBeTruthy();
  expect(screen.getByTestId("task-manager-panel").textContent).toContain(PANEL.opens.supervisor);
  await pass(MANAGER_CLAIM_MS);
  expect(screen.queryByText(SAYS)).toBeNull();
  const panel = screen.getByTestId("task-manager-panel");
  expect(panel.textContent).toContain(PANEL.opens.operator);
  expect(panel.textContent).toContain(NOT);
  expect(document.body.textContent?.split(NOT).length).toBe(2);
  expect(within(panel).getByRole("button", { name: /Retry/ })).toBeTruthy();
  // Nothing is coming now, so the pace ends.
  const read = urls.length;
  await pass(5 * MANAGER_CLAIM_MS);
  expect(urls.length).toBe(read);
});

test("Merge shows only when the server offers it: a task Muxxy merges itself is served no merge", () => {
  show({ ...READY, standing: { owner: "supervisor", situation: "merge_due", moves: ["cancel"], recommended: null } } as unknown as Task);
  expect(screen.queryByRole("button", { name: "Merge" })).toBeNull();
});

test("a task an outside system holds offers no Merge and no Retry, however it last ended", () => {
  const held = { owner: "outside", system: "actions", situation: "outside", reason: "GitHub Actions is down.", moves: ["merge", "retry"] };
  const ready = show({ ...READY, standing: held } as unknown as Task);
  expect(screen.queryByRole("button", { name: /Merge|Retry|Cancel task/ })).toBeNull();
  void ready;
});

test("the status alone offers no Merge and no Retry: a task with no standing has neither", () => {
  show({ ...TASK, standing: null } as unknown as Task);
  expect(screen.queryByRole("button", { name: "Merge" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
});

test("Merge shows when the Task Manager hands the merge to a person", () => {
  show(READY);
  expect(screen.getByRole("button", { name: "Merge" })).toBeTruthy();

});

test("Merge is busy from the press, and a refusal shows in its dialog", async () => {
  let refuse!: () => void;
  vi.stubGlobal("fetch", () => new Promise<Response>((done) => (refuse = () => done(new Response(JSON.stringify({ detail: "The pull request has conflicts." }), { status: 409 })))));
  render(
    <MantineProvider theme={theme}>
      <TaskActions task={READY} merged={false} />
    </MantineProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Merge" }));
  const dialog = within(await screen.findByRole("dialog"));
  const merge = dialog.getByRole("button", { name: "Merge" });
  fireEvent.click(merge);
  expect(merge.getAttribute("data-loading")).toBe("true");
  refuse();
  const failed = await dialog.findByTestId("confirm-failed");
  expect(failed.textContent).toContain("The pull request has conflicts.");
  expect(failed.textContent).toContain("Nothing changed.");
});
