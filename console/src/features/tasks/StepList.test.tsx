import { fireEvent, render, screen, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { beforeEach, expect, test } from "vitest";
import type { MhEvent } from "../../api";
import { theme } from "../../theme";
import { TaskPath } from "./TaskPath";
import { steps } from "./path";
import { summary } from "./StepList";

let n = 0;
let clock = Date.parse("2026-12-01T19:50:00Z");
const ev = (event_type: string, payload: Record<string, unknown> = {}, after = 0, more: Partial<MhEvent> = {}): MhEvent => {
  clock += after * 1000;
  return { position: ++n, event_id: String(n), event_type, time_utc: new Date(clock).toISOString(), source: "", actor: null, run_id: null, task_id: "t", payload, ...more };
};
const run = (id: number, kind: string, tier: string, seconds: number): MhEvent[] => [
  ev("run_prompt", { kind, run_id: `t:run-${id}` }, 0, { run_id: `t:run-${id}` }),
  ev("run_finished", { turns: 10, usage: { usd: 0.5 } }, seconds, { run_id: `t:run-${id}` }),
  ev("attempt_finished", { attempt: id, tier, candidate: "harness:pi/claude:claude-opus-5-5", decision: "finished", spent_usd: "0.5" }, 1, { run_id: `t:run-${id}` }),
];

// Like #873's task: its first try changed nothing and Muxxy ran it again; then a pull request, failed checks, a
// fix, and checks that it waits for now.
const RETRIED = (): MhEvent[] => [
  ev("task_created", { status: "queued" }), ev("task_admitted", {}, 3), ev("task_status_changed", { from: "queued", to: "running" }),
  ...run(1, "task", "complex", 60),
  ev("task_status_changed", { from: "running", to: "failed", reason: "run 1 finished, but pi changed nothing" }, 5),
  ev("task_retried", { action: "retry" }, 50, { actor: "supervisor" }),
  ev("task_status_changed", { from: "failed", to: "queued" }),
  ev("task_status_changed", { from: "queued", to: "running" }, 5),
  ...run(2, "task", "complex", 120),
  ev("pull_request_opened", { pr_url: "https://github.com/o/r/pull/873", files: ["a"] }, 5),
  ev("pull_request_checks", { state: "failed", failed: ["dependency audit"] }, 600),
  ...run(3, "fix", "fix", 90),
  ev("pull_request_checks", { state: "pending", failed: [] }, 1),
];

function show(events: MhEvent[], doing?: string) {
  render(
    <MantineProvider theme={theme}>
      <TaskPath events={events} doing={doing} onOpenRun={() => undefined} onOpenReviews={() => undefined} />
    </MantineProvider>,
  );
}

beforeEach(() => localStorage.clear());

test("the steps are one list by default: the earlier try is closed and named, and Now is only on the last step", () => {
  const events = RETRIED();
  show(events, "its pull request is open, waiting for its checks at 0123456789ab");
  const list = screen.getByTestId("step-list");
  expect(within(list).getByTestId("try-1").textContent).toBe("▸ Try 1: run 1 finished, but pi changed nothing. Muxxy ran it again.");
  expect(within(list).queryByText(/Earlier try failed/)).toBeNull();
  const marked = within(list).getAllByText("Now");
  expect(marked).toHaveLength(1);
  const path = steps(events);
  expect(screen.getByTestId(`list-step-${path.at(-1)!.key}`).textContent).toContain("Now");
  expect(screen.getByTestId("path-summary").textContent).toContain("Muxxy is working: its pull request is open, waiting for its checks at 0123456789ab.");
  // A step that came again says why, never only that it came back.
  for (const again of within(list).queryAllByTestId("step-again")) expect(again.textContent).not.toMatch(/^(back again|Queued again)$/i);

  // Opened, the try shows its steps, its run among them.
  const before = within(list).getAllByRole("button").length;
  fireEvent.click(within(list).getByTestId("try-1"));
  expect(within(list).getByTestId("try-1").getAttribute("aria-expanded")).toBe("true");
  expect(within(list).getAllByRole("button").length).toBeGreaterThan(before);
});

test("a step opens to show its times and words, and the chosen view is kept", () => {
  const events = RETRIED();
  show(events);
  const last = steps(events).at(-1)!;
  fireEvent.click(screen.getByTestId(`list-step-${last.key}`));
  expect(screen.getByTestId("list-opened")).toBeTruthy();

  fireEvent.click(screen.getByText("Diagram"));
  expect(localStorage.getItem("mh:task-steps-view")).toBe("diagram");
  expect(screen.getByTestId("path-row-0")).toBeTruthy();
});

test("the summary says what the task does, and an ended task says its outcome with no Now", () => {
  const ended = [...RETRIED(), ev("task_status_changed", { from: "running", to: "closed", reason: "merged" }, 5)];
  const path = steps(ended);
  expect(path.some((s) => s.now)).toBe(false);
  expect(summary(path)).toEqual({ now: "Closed: merged.", next: "" });
  expect(summary([])).toMatchObject({ now: "Nothing has happened yet." });
  expect(summary(steps(RETRIED())).next).toBe("Next, a review once the checks pass, or a fix if they fail.");
});
