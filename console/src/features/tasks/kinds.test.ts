// Created by the meta-harness in run t-7bf226cab0f6:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { expect, test } from "vitest";
import { BOX_KINDS, KIND_COLORS, KIND_ICONS, boxIcon, boxKind } from "./kinds";
import { COLORS } from "./TaskPath";

test("every kind has its own icon and its own color", () => {
  expect(new Set(BOX_KINDS.map((k) => KIND_ICONS[k])).size).toBe(BOX_KINDS.length);
  expect(new Set(BOX_KINDS.map((k) => KIND_COLORS[k])).size).toBe(BOX_KINDS.length);
});

test("a planner's run differs from a task run, and the two ends differ", () => {
  const run = { kind: "run" as const, title: "Task run" };
  expect(boxKind(run)).toBe("run");
  expect(boxKind(run, true)).toBe("planner");
  expect(KIND_ICONS.planner).not.toBe(KIND_ICONS.run);
  expect(KIND_ICONS.wait).not.toBe(KIND_ICONS.parked);
  expect(boxKind({ kind: "end", title: "Canceled" })).toBe("canceled");
  expect(boxKind({ kind: "end", title: "Closed" })).toBe("closed");
});

test("no kind uses a color for how a step went, or for Now", () => {
  const taken = [...Object.values(COLORS), "blue"];
  for (const k of BOX_KINDS) for (const name of taken) expect(KIND_COLORS[k]).not.toContain(`-${name}-`);
});

test("failed, stopped and passed checks boxes show different icons, and a round still going keeps the kind's own", () => {
  const box = (outcome?: "passed" | "failed" | "stopped") => boxIcon({ kind: "checks", title: "Checks", outcome });
  expect(new Set([box("passed"), box("failed"), box("stopped")]).size).toBe(3);
  expect(box()).toBe(KIND_ICONS.checks);
  expect(boxIcon({ kind: "merge_checks", title: "x", outcome: "failed" })).toBe(box("failed"));
  expect(boxIcon({ kind: "merge_checks", title: "x", outcome: "passed" })).toBe(KIND_ICONS.merge_checks);
});
