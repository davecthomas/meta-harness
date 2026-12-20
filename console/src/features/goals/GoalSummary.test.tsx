// Created by the meta-harness in run t-d1e597046c17:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { expect, test, vi } from "vitest";
import { GoalSummary } from "./GoalSummary";
import { LOCKED_SENTENCE } from "./steps/locked";
import { changeLink } from "./changeLink";
import type { Goal } from "../../api";
import { theme } from "../../theme";

vi.mock("../repos/RepoMarker", () => ({ RepoMarker: ({ repo }: { repo: string }) => <span data-testid="marker">base of {repo}</span> }));

function goal(more: Record<string, unknown> = {}): Goal {
  return {
    id: "g-1",
    statement: "Fix it",
    repos: ["o/r"],
    repo_reasons: { "o/r": "It holds the code." },
    label: "mh:fix",
    modality: "fix",
    status: "active",
    tracker: "github",
    tracker_settings: {},
    max_usd: "50",
    started_at: "2026-11-08T20:41:00Z",
    ...more,
  } as unknown as Goal;
}

function show(g: Goal, open = true) {
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <GoalSummary goal={g} changes={open} />
      </MemoryRouter>
    </MantineProvider>,
  );
}

const href = (name: string) => screen.getByRole("link", { name }).getAttribute("href");

test("the link names the page at a step", () => {
  expect(changeLink("g-1", 3)).toBe("/goals/g-1/change?step=3");
});

test("it shows each repo with its base mark and Muxxy's reason, under the id goal-repos", () => {
  show(goal());
  const repos = document.getElementById("goal-repos")!;
  expect(within(repos).getByText("o/r")).toBeTruthy();
  expect(within(repos).getByTestId("marker")).toBeTruthy();
  expect(within(repos).getByText("It holds the code.")).toBeTruthy();
  expect(screen.getByText("About this goal")).toBeTruthy();
  expect(screen.getByText(LOCKED_SENTENCE)).toBeTruthy();
});

test("each row's pencil opens the page at its step", () => {
  show(goal());
  expect(href("Change repos")).toBe("/goals/g-1/change?step=2");
  expect(href("Change label")).toBe("/goals/g-1/change?step=3");
  expect(href("Change how much Muxxy does without asking")).toBe("/goals/g-1/change?step=4&field=autonomy");
  expect(href("Change budget")).toBe("/goals/g-1/change?step=4&field=budget");
  expect(screen.getAllByRole("link")).toHaveLength(4);
});

test("a label kept under More opens step 4", () => {
  show(goal({ spec: { name: "spec.md", chars: 10 }, label: null }));
  expect(href("Change label")).toBe("/goals/g-1/change?step=4&field=label");
  expect(screen.getByText("The spec")).toBeTruthy();
});

test("a label with no watch says what it does; a watching goal and no label do not", () => {
  const line = /join it until the goal is met/;
  const { unmount } = render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <GoalSummary goal={goal()} changes />
      </MemoryRouter>
    </MantineProvider>,
  );
  expect(screen.getByText(line)).toBeTruthy();
  unmount();
  show(goal({ watch: { repos: [], since: "2026-11-08T20:41:00Z", stopped_at: null, last: null } }));
  expect(screen.queryByText(line)).toBeNull();
  document.body.innerHTML = "";
  show(goal({ label: null }));
  expect(screen.queryByText(line)).toBeNull();
});

test("picked issues with no label say so, and a goal not started says so", () => {
  show(goal({ label: null, started_at: null }));
  expect(screen.getByText("Picked issues")).toBeTruthy();
  expect(screen.getByText("Not started")).toBeTruthy();
});

test("an ended goal shows the rows with no pencils", () => {
  show(goal({ status: "met" }), false);
  expect(screen.queryAllByRole("link")).toHaveLength(0);
  expect(screen.getByText("o/r")).toBeTruthy();
});
