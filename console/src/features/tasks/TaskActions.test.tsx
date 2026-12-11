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

test("after a retry that never happens, the reason shows", () => {
  failed({ coming: false, says: "", until: null, reason: NOT });
  expect(screen.getByText(NOT)).toBeTruthy();
  expect(screen.queryByText(SAYS)).toBeNull();
});

test("the claim's line gives way to the reason when it runs out in the browser", async () => {
  // On a fake clock: a real one made this pass or fail by how busy the machine was (main, 2026-12-02).
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "Date"] });
  try {
    failed({ coming: true, says: SAYS, until: new Date(Date.now() + 60_000).toISOString(), reason: "" });
    expect(screen.getByText(SAYS)).toBeTruthy();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(61_000);
    });
    expect(screen.queryByText(SAYS)).toBeNull();
    expect(screen.getByText(NOT)).toBeTruthy();
  } finally {
    vi.useRealTimers();
  }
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
