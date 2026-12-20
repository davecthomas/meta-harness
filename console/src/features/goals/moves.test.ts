import { expect, test } from "vitest";
import { may } from "./moves";

test("a goal's controls follow the moves served for its viewer", () => {
  const open = { ended: false };
  expect(may({ ...open, mine: true, moves: ["cancel", "change", "follow_up"] }, "change")).toBe(true);
  expect(may({ ...open, mine: false, moves: [] }, "change")).toBe(false);
  expect(may({ ...open, mine: false, moves: [] }, "follow_up")).toBe(false);
  expect(may({ ended: true, mine: false, moves: [] }, "delete")).toBe(false);
});

test("a goal from a planner from before, with no mine, keeps the page's old rule for its own moves", () => {
  // The old planner served the header's moves only, so its fields stay while the goal is open.
  expect(may({ ended: false, moves: ["pause", "cancel"] }, "change")).toBe(true);
  expect(may({ ended: true, moves: ["reopen"] }, "change")).toBe(false);
  expect(may({ ended: false, moves: ["pause", "cancel"] }, "follow_up")).toBe(true);
  expect(may({ ended: true, moves: ["reopen"] }, "delete")).toBe(true);
  expect(may({ ended: false, moves: ["pause", "cancel"] }, "delete")).toBe(false);
  expect(may({ ended: true, mine: true, moves: ["reopen", "follow_up"] }, "delete")).toBe(false);
  // The header's own moves are read as served.
  expect(may({ ended: false, moves: ["cancel"] }, "pause")).toBe(false);
});
