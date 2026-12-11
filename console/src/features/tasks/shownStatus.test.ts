import { expect, test } from "vitest";
import type { TaskStanding } from "../../api";
import { statusOf, taskLive } from "./shownStatus";

// The label itself is the server's (src/meta_harness/shown.py, tests/test_shown.py): a page draws it.
test("a task shows the status the server serves, whatever its own fields say", () => {
  expect(statusOf({ id: "t-1", status: "blocked", shown: "paused_with_goal" })).toBe("paused_with_goal");
  expect(statusOf({ id: "t-1", status: "running", shown: "pausing" })).toBe("pausing");
  expect(statusOf({ id: "t-1", status: "running", shown: "needs_budget" })).toBe("needs_budget");
});

test("a task read before the server served it shows its stored status", () => {
  expect(statusOf({ id: "t-1", status: "queued" })).toBe("queued");
});

test("a task the list of needs asks about shows Needs you, unless it is over or an outside system holds it", () => {
  const needed = new Set(["t-1"]);
  expect(statusOf({ id: "t-1", status: "failed", shown: "failed" }, needed)).toBe("needs_you");
  expect(statusOf({ id: "t-2", status: "failed", shown: "failed" }, needed)).toBe("failed");
  expect(statusOf({ id: "t-1", status: "failed", shown: "waits_outside" }, needed)).toBe("waits_outside");
  const over = { owner: "", situation: "closed", over: true } as never;
  expect(statusOf({ id: "t-1", status: "closed", shown: "closed", standing: over }, needed)).toBe("closed");
});

test("a task goes on while its standing says so, and before its first standing while the Task API says it has not ended", () => {
  const open = { owner: "workflow", over: false } as TaskStanding;
  const over = { owner: "workflow", over: true } as TaskStanding;
  // The Task Manager has not looked at it yet: the Task API's ended decides.
  expect(taskLive(null, false)).toBe(true);
  expect(taskLive(undefined, false)).toBe(true);
  expect(taskLive(null, true)).toBe(false);
  // A read that does not say is not taken as going.
  expect(taskLive(null)).toBe(false);
  // Once a standing exists it decides.
  expect(taskLive(open, true)).toBe(true);
  expect(taskLive(over, false)).toBe(false);
});
