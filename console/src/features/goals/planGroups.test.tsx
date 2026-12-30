// Created by Muxxy in run t-e79beecc7b68:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { cleanup, render, screen, fireEvent, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter, useLocation } from "react-router-dom";
import { afterEach, describe, expect, test, vi } from "vitest";
import type { Goal, GoalPlan as Plan, PlanDraft } from "../../api";
import { theme } from "../../theme";
import { ApprovedPlan, GoalPlan } from "./GoalPlan";
import { groupsOf, limitOf } from "./planGroups";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const GOAL = { id: "g-1", title: "Add exports", statement: "Let users export.", repos: ["o/a", "o/b"], label: "meta-harness:goal-g-1", status: "planning", moves: ["cancel", "change"] } as Goal;

function draft(draft_id: string, repo: string, depends_on: string[] = [], limit_usd?: string | null): PlanDraft {
  return { draft_id, repo, title: `Build ${draft_id}`, body: `Build ${draft_id}.`, labels: [], depends_on, size: "s", ...(limit_usd === undefined ? {} : { limit_usd }) };
}

function planOf(drafts: PlanDraft[], status = "planning"): Plan {
  return {
    goal_id: "g-1", status, planning_task_id: null, approved_at: status === "planning" ? null : "2026-11-10T10:00:00Z", label: "meta-harness:goal-g-1",
    plan: { version: 1, drafts, invalid: [], source: "planned", task_id: "t-plan", note: null, created: {}, created_by: "planner", created_at: "2026-11-10T10:00:00Z" },
    decision: { state: status === "planning" ? "ready" : "approved", says: "", buttons: [], planning: status === "planning", review_first: false, review_button: null, review_again: null, note: "" },
  } as Plan;
}

function Where() {
  return <div data-testid="where">{useLocation().search}</div>;
}

function show(plan: Plan, at = "/", approved = false) {
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify(plan), { status: 200, headers: { "Content-Type": "application/json" } })));
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={[at]}>
        {approved ? <ApprovedPlan goal={GOAL} /> : <GoalPlan goal={GOAL} embedded onApproved={() => undefined} />}
        <Where />
      </MemoryRouter>
    </MantineProvider>,
  );
}

const TWO = [draft("store", "o/a", [], "1.50"), draft("api", "o/b", ["store"], "2.25"), draft("ui", "o/a", ["api"], "3.00")];

describe("grouping the new tasks by repo", () => {
  test("the switch shows for tasks in two repos", async () => {
    show(planOf(TWO));
    expect(await screen.findByTestId("group-switch")).toBeTruthy();
    expect(screen.getByText("By repo")).toBeTruthy();
  });

  test("the switch is left out for one repo", async () => {
    show(planOf([draft("store", "o/a"), draft("api", "o/a", ["store"])]));
    await screen.findByTestId("plan-stage-1");
    expect(screen.queryByTestId("group-switch")).toBeNull();
  });

  test("the switch is left out of an approved plan", async () => {
    show(planOf(TWO, "active"), "/", true);
    await screen.findAllByText("Build store");
    expect(screen.queryByTestId("group-switch")).toBeNull();
  });

  test("?group=repo opens by repo, each task under its repo with its stage, and the switch sets the address", async () => {
    show(planOf(TWO), "/?group=repo");
    const a = await screen.findByTestId("plan-repo-o/a");
    expect(within(a).getByText("2 tasks")).toBeTruthy();
    expect(within(a).getByTestId("draft-store")).toBeTruthy();
    expect(within(a).getByTestId("draft-ui")).toBeTruthy();
    expect(within(a).getByText("Stage 3")).toBeTruthy();
    expect(within(screen.getByTestId("plan-repo-o/b")).getByTestId("draft-api")).toBeTruthy();
    fireEvent.click(screen.getByText("By stage"));
    await screen.findByTestId("plan-stage-1");
    expect(screen.getByTestId("where").textContent).toBe("");
    fireEvent.click(screen.getByText("By repo"));
    await screen.findByTestId("plan-repo-o/a");
    expect(screen.getByTestId("where").textContent).toBe("?group=repo");
  });

  test("one repo ignores ?group=repo", async () => {
    show(planOf([draft("store", "o/a"), draft("api", "o/a", ["store"])]), "/?group=repo");
    await screen.findByTestId("plan-stage-1");
    expect(screen.queryByTestId("plan-repo-o/a")).toBeNull();
  });

  test("each group says up to the sum of its tasks' limits", async () => {
    show(planOf(TWO), "/?group=repo");
    expect((await screen.findByTestId("plan-repo-o/a")).textContent).toContain("up to $4.50");
    expect(screen.getByTestId("plan-repo-o/b").textContent).toContain("up to $2.25");
  });

  test("a group shows no amount with an unsized task, and none without any limit", async () => {
    show(planOf([draft("store", "o/a", [], "1.00"), draft("api", "o/b", ["store"], null)]));
    await screen.findByTestId("plan-stage-1");
    expect(screen.getByTestId("plan-stage-1").textContent).toContain("up to $1.00");
    expect(screen.getByTestId("plan-stage-2").textContent).not.toContain("up to");
    cleanup();
    show(planOf([draft("store", "o/a"), draft("api", "o/b", ["store"])]));
    await screen.findByTestId("plan-stage-1");
    expect(screen.queryByTestId("group-limit")).toBeNull();
  });
});

describe("a group's limit", () => {
  const saved = TWO;
  test("an edited task, and an added one, leave the group without an amount", () => {
    expect(limitOf(saved, saved)).toBe("$6.75");
    const edited = saved.map((d) => (d.draft_id === "api" ? { ...d, title: "Changed" } : d));
    expect(limitOf(edited, saved)).toBeNull();
    expect(groupsOf(edited, "repo", saved).map((g) => g.limit)).toEqual(["$4.50", null]);
    expect(limitOf([...saved, draft("new", "o/a", [], "1.00")], saved)).toBeNull();
  });
});
