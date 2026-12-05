import { expect, test } from "vitest";
import { statusOf } from "./shownStatus";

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
