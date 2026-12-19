// A goal's status reads how it ended from the planner (planner/goal_types.py ending), which serves it on every goal
// row and every short list of goals.
import { expect, test } from "vitest";
import { goalStatus } from "./api";

test("a goal shows the ending the planner serves", () => {
  expect(goalStatus({ status: "paused", started_at: "x", ending: "planned" })).toBe("planned");
  expect(goalStatus({ status: "paused", started_at: "x", ending: "accepted" })).toBe("accepted");
  expect(goalStatus({ status: "paused", started_at: "x", ending: null })).toBe("paused");
  expect(goalStatus({ status: "active", started_at: "x", ending: null })).toBe("active");
});

test("a goal with no ending shows its status, and a paused one that never started is not started", () => {
  expect(goalStatus({ status: "paused", started_at: null, ending: null })).toBe("not_started");
  // Met and canceled say how a goal that ended its work ended: the planner serves them no ending.
  expect(goalStatus({ status: "met", started_at: "x", ending: null })).toBe("met");
  expect(goalStatus({ status: "canceled", started_at: null, ending: null })).toBe("canceled");
});

test("a goal shown from no more than its status shows its status", () => {
  expect(goalStatus({ status: "paused" })).toBe("paused");
  expect(goalStatus({ status: "active" })).toBe("active");
});
