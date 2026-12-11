import { render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { expect, test } from "vitest";
import type { GoalStanding as Standing } from "../../api";
import { saysOnce } from "../../saysOnce";
import { theme } from "../../theme";
import { GoalStanding } from "./GoalStanding";

const waiting: Standing = {
  state: "needs_you",
  reason: "nothing in it is moving: 2 tasks wait on you",
  ask: "Each one below says what to do. The goal goes on as soon as one of them is unstuck.",
  yours: [
    { task_id: "t-1", title: "Record prompts", reason: "the task failed", ask: "Read why it failed, then retry it.", since: "2026-11-12T09:00:00Z" },
    { task_id: "t-2", title: "Size issues", reason: "its review is clean", ask: "Merge the pull request.", since: "2026-11-12T10:00:00Z" },
  ],
  moving: 0,
  said: {
    text: "Nothing in it is moving: 2 tasks wait on you. Each one below says what to do. The goal goes on as soon as one of them is unstuck.",
    raw: "nothing in it is moving: 2 tasks wait on you",
    raw_by: "muxxy",
    kind: "goal_standing",
    wordings: {},
  },
};

function show(standing: Standing | null, more: { explained?: Set<string>; needs?: { action: "raise_budget" | "raise_or_stop_watching" | "approve_plan" | "merge" }[] } = {}) {
  const shown = render(<MantineProvider theme={theme}><MemoryRouter><GoalStanding standing={standing} {...more} /></MemoryRouter></MantineProvider>);
  saysOnce(shown.container);
  return shown;
}

test("one alert per cause: a task the failures alert explains is not listed again, and a budget is the budget alert's", () => {
  const some = show(waiting, { explained: new Set(["t-1"]) });
  const shown = screen.getByTestId("goal-standing").textContent ?? "";
  expect(shown).toContain("Size issues");
  expect(shown).not.toContain("Record prompts");
  some.unmount();

  const all = show(waiting, { explained: new Set(["t-1", "t-2"]) });
  expect(screen.queryByTestId("goal-standing")).toBeNull();
  all.unmount();

  // The goal's needs, from the one list, say what another part of the page already says in full.
  for (const action of ["raise_budget", "raise_or_stop_watching", "approve_plan"] as const) {
    const elsewhere = show({ ...waiting, yours: [] }, { needs: [{ action }] });
    expect(screen.queryByTestId("goal-standing")).toBeNull();
    elsewhere.unmount();
  }
  show({ ...waiting, yours: [] }, { needs: [{ action: "merge" }] });
  expect(screen.getByTestId("goal-standing")).toBeTruthy();
});

test("a goal an outside system holds says what it waits on, and never that it needs you", () => {
  show({ ...waiting, outside: "actions" });
  expect(screen.queryByTestId("goal-standing")).toBeNull();
  expect(screen.getByTestId("goal-waits-outside").textContent).toBe("Waiting on an outside service. Nothing needed from you.");
});

test("a goal with nothing moving says it waits on you, and what each task needs", () => {
  show(waiting);
  const shown = screen.getByTestId("goal-standing").textContent ?? "";
  expect(shown).toContain("This goal needs you");
  expect(shown).toContain("Nothing in it is moving: 2 tasks wait on you.");
  // The reason as recorded is Muxxy's own text, so the sentence is drawn once and nothing sits under Details.
  expect(screen.queryByTestId("said-details")).toBeNull();
  expect(shown).toContain("Record prompts: Read why it failed, then retry it.");
  expect(screen.getByRole("link", { name: "Size issues" }).getAttribute("href")).toBe("/tasks/t-2");
});

test("a goal that is moving, held or done shows nothing", () => {
  for (const state of ["moving", "held", "idle", "done"] as const) {
    const { unmount } = show({ ...waiting, state });
    expect(screen.queryByTestId("goal-standing")).toBeNull();
    unmount();
  }
  show(null);
  expect(screen.queryByTestId("goal-standing")).toBeNull();
});
