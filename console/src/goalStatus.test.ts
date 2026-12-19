// A goal's status reads how it ended from the planner (planner/goal_types.py ending), and an older planner's goal,
// served with no ending, keeps the rule from before.
import { expect, test } from "vitest";
import { goalStatus } from "./api";

test("a goal shows the ending the planner serves, whatever plan_only says", () => {
  expect(goalStatus({ status: "paused", started_at: "x", plan_only: false, plan_approved_at: "x", ending: "planned" })).toBe("planned");
  expect(goalStatus({ status: "paused", started_at: "x", plan_only: true, plan_approved_at: "x", ending: null })).toBe("paused");
  expect(goalStatus({ status: "paused", started_at: null, plan_only: true, plan_approved_at: "x", ending: null })).toBe("not_started");
  expect(goalStatus({ status: "active", started_at: "x", plan_only: false, plan_approved_at: "x", ending: null })).toBe("active");
});

test("a goal served with no ending is planned when it only plans and its plan is approved", () => {
  expect(goalStatus({ status: "paused", started_at: "x", plan_only: true, plan_approved_at: "x" })).toBe("planned");
  expect(goalStatus({ status: "paused", started_at: "x", plan_only: true, plan_approved_at: null })).toBe("paused");
  expect(goalStatus({ status: "paused", started_at: "x", plan_only: false, plan_approved_at: "x" })).toBe("paused");
  expect(goalStatus({ status: "paused", started_at: null })).toBe("not_started");
});

test("a goal in a short list shows how it ended, and one from an older planner with no started_at shows its status", () => {
  expect(goalStatus({ status: "paused", started_at: "x", ending: "planned" })).toBe("planned");
  expect(goalStatus({ status: "paused", started_at: null, ending: null })).toBe("not_started");
  expect(goalStatus({ status: "paused" })).toBe("paused");
  expect(goalStatus({ status: "active" })).toBe("active");
});
