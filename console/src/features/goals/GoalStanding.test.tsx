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

function show(standing: Standing | null, needs: { action: "raise_budget" | "raise_or_stop_watching" | "approve_plan" | "merge" }[] = []) {
  const shown = render(<MantineProvider theme={theme}><MemoryRouter><GoalStanding standing={standing} needs={needs} /></MemoryRouter></MantineProvider>);
  saysOnce(shown.container);
  return shown;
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

test("a goal that is moving, held or done shows nothing", () => {
  for (const state of ["moving", "held", "idle", "done"] as const) {
    const { unmount } = show({ ...waiting, state });
    expect(screen.queryByTestId("goal-standing")).toBeNull();
    unmount();
  }
  show(null);
  expect(screen.queryByTestId("goal-standing")).toBeNull();
});
