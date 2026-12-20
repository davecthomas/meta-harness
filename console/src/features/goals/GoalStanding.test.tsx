import { render, screen, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { expect, test } from "vitest";
import type { GoalStanding as Standing, Stage } from "../../api";
import type { Need, NeedAction } from "./needActions";
import { saysOnce } from "../../saysOnce";
import { theme } from "../../theme";
import { GoalStanding } from "./GoalStanding";

const waiting: Standing = {
  state: "needs_you",
  reason: "nothing in it is moving, and it needs you for 2 things",
  ask: "Each one says what to do. The goal goes on as soon as one of them is done.",
  yours: [],
  moving: 0,
  said: {
    text: "Nothing in it is moving, and it needs you for 2 things. Each one says what to do. The goal goes on as soon as one of them is done.",
    raw: "nothing in it is moving, and it needs you for 2 things",
    raw_by: "muxxy",
    kind: "goal_standing",
    wordings: {},
  },
};

function show(standing: Standing | null, needs: (Partial<Need> & { action: NeedAction; stops?: Stage[] })[] = []) {
  const listed = needs.map((need) => ({ what: "Why it waits.", ref: "", ...need }));
  const shown = render(<MantineProvider theme={theme}><MemoryRouter><GoalStanding standing={standing} needs={listed} goalId="g-1" /></MemoryRouter></MantineProvider>);
  saysOnce(shown.container);
  return shown;
}

// A standing as the planner serves it, its sentence made from reason and ask (said.standing_served).
function standingOf(state: Standing["state"], reason: string, ask: string, stage: Stage | null): Standing {
  const text = `${reason[0].toUpperCase()}${reason.slice(1)}. ${ask}`;
  return { state, reason, ask, yours: [], moving: 0, stage, said: { text, raw: text, raw_by: "muxxy", kind: "goal_standing", wordings: {} } };
}

test("a goal with nothing moving says, in the planner's one sentence, that it needs you and how much", () => {
  show(waiting, [{ action: "merge" }, { action: "merge" }]);
  const shown = screen.getByTestId("goal-standing").textContent ?? "";
  expect(shown).toContain("This goal needs you");
  expect(shown).toContain("Nothing in it is moving, and it needs you for 2 things.");
  // The reason as recorded is Muxxy's own text, so the sentence is drawn once and nothing sits under Details.
  expect(screen.queryByTestId("said-details")).toBeNull();
});

test("needs another part of the page says in full leave the banner to that part", () => {
  for (const action of ["raise_budget", "raise_or_stop_watching", "approve_plan"] as const) {
    const elsewhere = show(waiting, [{ action }]);
    expect(screen.queryByTestId("goal-standing")).toBeNull();
    elsewhere.unmount();
  }
  show(waiting, [{ action: "approve_plan" }, { action: "merge" }]);
  expect(screen.getByTestId("goal-standing")).toBeTruthy();
});

test("a goal an outside system holds says what it waits on, and never that it needs you", () => {
  show({ ...waiting, outside: "actions" });
  expect(screen.queryByTestId("goal-standing")).toBeNull();
  expect(screen.getByTestId("goal-waits-outside").textContent).toBe("Waiting on an outside service. Nothing needed from you.");
});

test("a goal working a stage of its document says what Muxxy does now at every stage", () => {
  const lines: [Stage, string, string][] = [
    ["review", "Muxxy is reviewing the document", "The findings show under Document review when it ends."],
    ["improve", "Muxxy is fixing the document in pull request #1852", "Once it merges, Muxxy reviews the document again."],
    ["improve", "the pull request that fixes the document merged", "Muxxy reviews the document again next."],
  ];
  for (const [stage, reason, ask] of lines) {
    const { unmount } = show(standingOf("held", reason, ask, stage));
    const line = screen.getByTestId("goal-standing");
    expect(line.textContent).toContain(`${reason[0].toUpperCase()}${reason.slice(1)}. ${ask}`);
    expect(line.textContent).not.toContain("This goal needs you");
    unmount();
  }
});

test("a goal that stopped after Improve says how it ended and offers Plan and Plan and build, never Resume", () => {
  const stopped = standingOf(
    "stopped",
    "the goal stopped after Muxxy fixed its document and the next review found nothing that blocks",
    "It goes on when you pick what comes next.",
    "improve",
  );

  show(stopped, [{ action: "plan_document", stops: ["plan", "build"] }, { action: "merge" }]);

  const line = screen.getByTestId("goal-standing");
  expect(line.getAttribute("data-state")).toBe("stopped");
  expect(line.textContent).not.toMatch(/paused|Resume/);
  const buttons = within(screen.getByTestId("goal-standing-buttons")).getAllByRole("button").map((b) => b.textContent);
  expect(buttons).toEqual(["Plan", "Plan and build"]);
});

test("a goal that stopped after its review offers each later stop", () => {
  show(standingOf("stopped", "the goal stopped after its document's review, which found nothing that blocks", "It goes on when you pick what comes next.", "review"), [
    { action: "improve_document", stops: ["improve", "plan", "build"] },
  ]);
  const buttons = within(screen.getByTestId("goal-standing-buttons")).getAllByRole("button").map((b) => b.textContent);
  expect(buttons).toEqual(["Improve", "Plan", "Plan and build"]);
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
