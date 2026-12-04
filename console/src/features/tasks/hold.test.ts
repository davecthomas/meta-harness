import { expect, test } from "vitest";
import { holdWords } from "./hold";

test("a system health task waiting for its own slots says so, and says how to start it when there are none", () => {
  const full = holdWords({ kind: "system_lane", reason: "r", detail: { holders: ["t-a", "t-b"], slots: 2 } });
  expect(full.line).toBe("The task slots kept for system health are all in use. This one starts when one finishes.");
  expect(full.short).toBe("waiting for a system health slot");
  const none = holdWords({ kind: "system_lane", reason: "r", detail: { holders: [], slots: 0 } });
  expect(none.line).toBe("No task slots are kept for system health. Set System health tasks in the task policy to start it.");
});
