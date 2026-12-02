import { expect, test } from "vitest";
import { listedStatus, shownStatus } from "./shownStatus";

const task = (status: string, status_reason = "", pr_url: string | null = "https://github.com/o/r/pull/1") => ({ id: "t-1", status, status_reason, pr_url });

test("the left pane's list turns until the merge, shows the merge until the task ends, and shows a need first", () => {
  const none = new Set<string>();
  expect(listedStatus(task("running", "its pull request is open, waiting for its checks"), none)).toBe("running");
  expect(listedStatus(task("running", "review 2 of its pull request is running"), none)).toBe("running");
  expect(listedStatus(task("running", "merged; waiting for the checks on the merge commit 0123456789ab"), none)).toBe("merged");
  expect(listedStatus(task("running", "tests failed on the merge commit, fixing it"), none)).toBe("merged");
  expect(listedStatus(task("running", "waiting for the checks on the merge commit"), new Set(["t-1"]))).toBe("needs_you");
  expect(listedStatus(task("closed"), none)).toBe("closed");
  // Other pages keep their status.
  expect(shownStatus(task("running"))).toBe("in_review");
});
