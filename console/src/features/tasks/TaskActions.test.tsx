import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import type { Task } from "../../api";
import { theme } from "../../theme";
import { describe, TaskActions } from "./TaskActions";

afterEach(() => vi.unstubAllGlobals());

// The served standing decides the buttons (moves.served): the moves a person is offered now.
const yours = (situation: string, moves: string[]) => ({ owner: "operator", situation, moves, recommended: moves[0] });
const TASK = { id: "t-1", title: "Fix it", status: "review_unresolved", pr_url: "https://github.com/o/r/pull/7", max_usd: "10.00", standing: yours("review_unresolved", ["retry", "merge_as_is", "start_over", "cancel"]) } as unknown as Task;
const READY = { ...TASK, status: "ready", standing: yours("ready", ["merge"]) } as unknown as Task;

function show(task: Task, merged = false) {
  const asked: { url: string; body: any }[] = [];
  const changed: Task[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    asked.push({ url, body: init?.body ? JSON.parse(String(init.body)) : null });
    return Promise.resolve(new Response(JSON.stringify({ ...task, status: "queued" }), { status: 202, headers: { "Content-Type": "application/json" } }));
  });
  render(
    <MantineProvider theme={theme}>
      <TaskActions task={task} merged={merged} onChanged={(t) => changed.push(t)} onError={() => undefined} />
    </MantineProvider>,
  );
  return { asked, changed };
}

test("an unresolved task offers Retry and Merge, and leaves Cancel to the Task Manager's moves", () => {
  show(TASK);
  expect(screen.getByRole("button", { name: "Retry" })).toBeTruthy();
  expect(screen.getByRole("button", { name: "Merge" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: /Cancel task|Clear|Mark done/ })).toBeNull();
});

test("Retry says what it will do, takes a spend limit and sends the task back", async () => {
  const { asked, changed } = show(TASK);
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  const dialog = await screen.findByRole("dialog", { name: "Retry the task" });
  expect(dialog.textContent).toContain("Its pull request goes through checks, review and fixes again");
  fireEvent.change(within(dialog).getByLabelText(/Spend limit/), { target: { value: "15" } });
  fireEvent.click(within(dialog).getByRole("button", { name: "Retry" }));
  await waitFor(() => expect(changed).toHaveLength(1));
  expect(asked[0]).toEqual({ url: "/v1/tasks/t-1/retry", body: { max_usd: 15 } });
});

test("Merge asks for the merge", async () => {
  const { asked } = show(READY);
  expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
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
  expect(describe("retry", { ...TASK, pr_url: null })).toContain("run from the start");
  expect(describe("cancel", TASK)).toContain("stays open on GitHub");
  expect(describe("merge", TASK)).toContain("merge queue");
  expect(describe("done", TASK)).toContain("closed");
});

const FAILED = { ...TASK, status: "failed", pr_url: null, standing: yours("failed", ["retry"]) } as unknown as Task;
const SAYS = "The Task Manager is retrying this task.";
const NOT = "The Task Manager did not retry this task within 2 minutes, so it is yours.";

function failed(retry: object | undefined) {
  return show({ ...FAILED, retry } as Task);
}

test("before the retry is due, Retry shows and no line", () => {
  failed({ coming: false, says: "", until: null, reason: "" });
  expect(screen.getByRole("button", { name: "Retry" })).toBeTruthy();
  expect(screen.queryByText(SAYS)).toBeNull();
});

test("while the Task Manager retries, Retry is hidden and its line shows", () => {
  failed({ coming: true, says: SAYS, until: new Date(Date.now() + 60_000).toISOString(), reason: "" });
  expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  expect(screen.getByText(SAYS)).toBeTruthy();
});

test("after a retry that never happens, Retry comes back with the reason", () => {
  failed({ coming: false, says: "", until: null, reason: NOT });
  expect(screen.getByRole("button", { name: "Retry" })).toBeTruthy();
  expect(screen.getByText(NOT)).toBeTruthy();
  expect(screen.queryByText(SAYS)).toBeNull();
});

test("Retry comes back when the claim runs out in the browser", async () => {
  // On a fake clock: a real one made this pass or fail by how busy the machine was (main, 2026-12-02).
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "Date"] });
  try {
    failed({ coming: true, says: SAYS, until: new Date(Date.now() + 60_000).toISOString(), reason: "" });
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(61_000);
    });
    expect(screen.getByRole("button", { name: "Retry" })).toBeTruthy();
    expect(screen.getByText(NOT)).toBeTruthy();
  } finally {
    vi.useRealTimers();
  }
});

test("with the remedy off, Retry shows with no line", () => {
  failed({ coming: false, says: "", until: null, reason: "" });
  expect(screen.getByRole("button", { name: "Retry" })).toBeTruthy();
  expect(screen.queryByText(SAYS)).toBeNull();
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

test("a canceled task can be run again when the server offers it", () => {
  show({ ...TASK, status: "canceled", standing: { owner: "planner", situation: "canceled", over: true, moves: ["retry"], recommended: null } } as unknown as Task);
  expect(screen.getByRole("button", { name: "Retry" })).toBeTruthy();
});

test("Merge shows when the Task Manager hands the merge to a person", () => {
  show(READY);
  expect(screen.getByRole("button", { name: "Merge" })).toBeTruthy();

});
