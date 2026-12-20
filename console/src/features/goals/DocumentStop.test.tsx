// Created by the meta-harness in run t-3d8f84571a1e:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { GoalSummary } from "./GoalSummary";
import { SpecView } from "./SpecView";
import { noTasksSaid, useTakesByLabel } from "./noTasks";
import type { Goal } from "../../api";
import { theme } from "../../theme";

vi.mock("../repos/RepoMarker", () => ({ RepoMarker: ({ repo }: { repo: string }) => <span>{repo}</span> }));

afterEach(() => vi.unstubAllGlobals());

const STAGES = ["review", "improve", "plan", "build"];
const TYPES = {
  types: [
    { name: "issues", label: "Issues", says: "", stages: ["plan", "build"], may_stop_after: ["plan", "build"], sysadmin: false },
    { name: "spec", label: "A document", says: "", stages: STAGES, may_stop_after: STAGES, sysadmin: false },
  ],
};

function serve() {
  vi.stubGlobal("fetch", (url: string) =>
    Promise.resolve(new Response(JSON.stringify(url === "/v1/goals/types" ? TYPES : {}), { status: url === "/v1/goals/types" ? 200 : 404, headers: { "Content-Type": "application/json" } })),
  );
}

// A goal from a document that stopped after its review.
const reviewed = {
  id: "g-1",
  statement: "Review it",
  repos: ["o/r"],
  repo_reasons: {},
  label: "mh:fix",
  status: "paused",
  tracker: "github",
  tracker_settings: {},
  max_usd: "50",
  started_at: "2026-11-08T20:41:00Z",
  spec: { name: "prd.md", chars: 10 },
  stages: STAGES,
  stage: "review",
  stop: "review",
} as unknown as Goal;

function Empty({ goal }: { goal: Goal }) {
  const byLabel = useTakesByLabel(goal);
  return <div data-testid="empty">{noTasksSaid(goal, "paused", byLabel)}</div>;
}

const wrap = (node: React.ReactNode) => render(<MantineProvider theme={theme}><MemoryRouter>{node}</MemoryRouter></MantineProvider>);

test("the summary of a document goal that stops after its review has no label line and shows when it started", async () => {
  serve();
  wrap(<GoalSummary goal={reviewed} changes />);
  await waitFor(() => expect(screen.getByTestId("goal-summary")).toBeTruthy());
  await new Promise((r) => setTimeout(r, 50));
  const text = screen.getByTestId("goal-summary").textContent ?? "";
  expect(text).not.toContain("join it until the goal is met");
  expect(text).not.toContain("Not started");
});

test("a label goal keeps its label line", async () => {
  serve();
  wrap(<GoalSummary goal={{ ...reviewed, spec: null, stages: ["plan", "build"], stage: "plan", stop: "build", status: "active", watch: undefined, tracker: "github" } as unknown as Goal} changes />);
  expect(await screen.findByText(/join it until the goal is met/)).toBeTruthy();
});

test("the document line of a goal before its plan says it reads the document, not that it was planned", () => {
  serve();
  wrap(<SpecView goalId="g-1" spec={{ name: "prd.md", chars: 10 }} />);
  const text = screen.getByTestId("goal-spec").textContent ?? "";
  expect(text).toContain("Reads the document");
  expect(text).not.toContain("Planned");
  expect(text).not.toContain("specification");
});

test("the document line says planned only for a goal that has a plan", () => {
  serve();
  wrap(<SpecView goalId="g-1" spec={{ name: "prd.md", chars: 10 }} planned />);
  const text = screen.getByTestId("goal-spec").textContent ?? "";
  expect(text).toContain("Planned from the document");
  expect(text).not.toContain("specification");
});

test("the empty sidebar of a document goal says no label and no issues", async () => {
  serve();
  wrap(<Empty goal={reviewed} />);
  await waitFor(() => expect(screen.getByTestId("empty").textContent).toBe("No tasks yet."));
  expect(screen.getByTestId("empty").textContent).not.toMatch(/label|issues/i);
});
