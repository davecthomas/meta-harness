// Created by the meta-harness in run t-54a18beba9fa:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { expect, test } from "vitest";

// A goal's repos, label, autonomy, budget, priority and parallel tasks are changed in one place, the Change goal
// page (steps/). No other file under the goals feature edits them in place.
const sources = import.meta.glob("./**/*.{ts,tsx}", { query: "?raw", import: "default", eager: true }) as Record<string, string>;

const REMOVED = ["LabelEdit", "ReposEdit", "RepoChoice", "AutonomyEdit", "PriorityEdit", "ParallelEdit", "BudgetEdit", "OverageEdit"];
const named = new RegExp(`\\b(${REMOVED.join("|")})\\b`);

// The files that name an inline edit of those settings, outside the steps and this test.
function editing(files: Record<string, string>): string[] {
  return Object.entries(files)
    .filter(([file, text]) => !file.startsWith("./steps/") && !file.endsWith("/onePlace.test.ts") && named.test(text))
    .map(([file]) => file);
}

test("no file outside steps/ edits those settings in place", () => {
  expect(Object.keys(sources).length).toBeGreaterThan(20);
  expect(editing(sources)).toEqual([]);
});

test("a file that imports a removed edit is caught", () => {
  expect(editing({ "./Other.tsx": `import { PriorityEdit } from "./GoalFields";` })).toEqual(["./Other.tsx"]);
  expect(editing({ "./steps/Own.tsx": `const PriorityEdit = 1;` })).toEqual([]);
});
