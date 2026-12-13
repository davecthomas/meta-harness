import { expect, test } from "vitest";
import { opening, reasonShown } from "./planReasons";

// The planner serves a decision's kind apart from its words (planner/plans.py OPENINGS), and the page puts the
// kind's opening back in front.
test("an issue the plan leaves out for its repo reads In another repo, then the planner's words", () => {
  const item = { decision: "leave_out", kind: "other_repo", reason: "The alerts code is in o/devflow." } as const;
  expect(opening(item)).toBe("In another repo:");
  expect(reasonShown(item)).toBe("In another repo: The alerts code is in o/devflow.");
});

test("a kind on an issue the plan runs opens nothing", () => {
  expect(reasonShown({ decision: "keep", kind: "other_repo", reason: "Ready." })).toBe("Ready.");
});
