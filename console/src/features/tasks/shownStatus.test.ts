import { expect, test } from "vitest";
import type { TaskStanding } from "../../api";
import { statusOf, taskEnded, taskLive } from "./shownStatus";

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

test("a task has ended once it is closed, failed or canceled", () => {
  for (const status of ["closed", "failed", "canceled"]) expect(taskEnded(status), status).toBe(true);
  for (const status of ["queued", "blocked", "running", "ready", "review_unresolved"]) expect(taskEnded(status), status).toBe(false);
});

test("a task goes on while its standing says so, and before its first standing while its status has not ended", () => {
  const open = { owner: "workflow", over: false } as TaskStanding;
  const over = { owner: "workflow", over: true } as TaskStanding;
  // The Task Manager has not looked at it yet: the status decides.
  expect(taskLive(null, "running")).toBe(true);
  expect(taskLive(undefined, "queued")).toBe(true);
  expect(taskLive(null, "closed")).toBe(false);
  expect(taskLive(null)).toBe(false);
  // Once a standing exists it decides, whatever the status says.
  expect(taskLive(open, "closed")).toBe(true);
  expect(taskLive(over, "running")).toBe(false);
});
