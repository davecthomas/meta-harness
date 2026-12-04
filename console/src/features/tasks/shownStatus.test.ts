import { expect, test } from "vitest";
import { listedStatus, shownStatus } from "./shownStatus";

import type { TaskStanding } from "../../api";

// The step the supervisor serves: Merge is the one that follows a merge.
const at = (name: string, over = false) => ({ owner: "workflow", situation: "x", step: { name, owner: "workflow" }, over }) as TaskStanding;
const task = (status: string, step = "", pr_url: string | null = "https://github.com/o/r/pull/1", over = false) => ({ id: "t-1", status, status_reason: "", pr_url, standing: step ? at(step, over) : null });

test("the left pane's list turns until the merge, shows the merge until the task ends, and shows a need first", () => {
  const none = new Set<string>();
  expect(listedStatus(task("running", "Running"), none)).toBe("running");
  expect(listedStatus(task("running", "Review"), none)).toBe("running");
  expect(listedStatus(task("running", "Merge"), none)).toBe("merged");
  expect(listedStatus(task("running", "Merge"), none)).toBe("merged");
  expect(listedStatus(task("running", "Merge"), new Set(["t-1"]))).toBe("needs_you");
  // A task that is over never reads as needing you, whatever the list holds.
  expect(listedStatus(task("closed", "Closed", null, true), new Set(["t-1"]))).toBe("closed");
  // With no standing the status is the task's own.
  expect(listedStatus(task("running"), none)).toBe("running");
  expect(listedStatus(task("closed"), none)).toBe("closed");
  // Other pages keep their status.
  expect(shownStatus(task("running"))).toBe("in_review");
});
