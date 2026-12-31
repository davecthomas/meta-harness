import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import type { Goal, GoalStanding as Standing, Stage } from "../../api";
import { forget } from "../../data";
import { OPEN_NEED, type Need, type NeedAction } from "./needActions";
import { saysOnce } from "../../saysOnce";
import { theme } from "../../theme";
import { GoalStanding, GoalStatusLine } from "./GoalStanding";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  forget();
});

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

// The question comes from the service with its buttons, so the banner offers what the Plan page does.
test("a plan that asks about an issue in no goal offers the question's own buttons in the banner", () => {
  const says = "Build the page waits for VL-12, which is open and in no goal.";
  const key = "settle_wait:g-1:jira:VL-12";
  const question = { key: "wait:jira:VL-12", kind: "wait" as const, says, ref: "jira:VL-12", buttons: [{ action: "add_waited" as const, label: "Add VL-12 to this goal" }, { action: "start_without" as const, label: "Start without it" }] };
  show({ ...standingOf("needs_you", says.slice(0, -1), "", "plan"), need: { action: "settle_wait", key } }, [{ action: "settle_wait", key, ref: "jira:VL-12", what: says, question }]);
  expect(screen.getByTestId("goal-standing").textContent).toContain(says);
  expect(within(screen.getByTestId("goal-standing-buttons")).getAllByRole("button").map((b) => b.textContent)).toEqual(["Add VL-12 to this goal", "Start without it"]);
});

test("needs another part of the page says in full leave the banner to that part", () => {
  for (const action of ["raise_budget", "raise_or_stop_watching"] as const) {
    const elsewhere = show(waiting, [{ action }]);
    expect(screen.queryByTestId("goal-standing")).toBeNull();
    elsewhere.unmount();
  }
  show(waiting, [{ action: "approve_plan" }, { action: "merge" }]);
  expect(screen.getByTestId("goal-standing")).toBeTruthy();
});

test("a goal a sysadmin stopped says their reason at the top, in the sentence its owner's notice says", () => {
  const text = 'The Muxxy sysadmin stopped this goal for this reason: "It spends far more than its issues need." Resume the goal to let its tasks start.';
  show({ state: "sysadmin_stopped", reason: text, ask: "", yours: [], moving: 0, said: { text, raw: text, raw_by: "muxxy", kind: "goal_standing", wordings: {} } });
  const shown = screen.getByTestId("goal-standing");
  expect(shown.getAttribute("data-state")).toBe("sysadmin_stopped");
  expect(shown.textContent).toContain('stopped this goal for this reason: "It spends far more than its issues need."');
  expect(within(shown).queryAllByRole("button")).toHaveLength(0);
});

test("a goal that waits for a sysadmin says so to a reader who is none, with nothing to press", () => {
  show(standingOf("waits_sysadmin", "it waits for a sysadmin to give the GitHub App the permission to change workflow files", "It goes on by itself after that.", null));
  const shown = screen.getByTestId("goal-standing");
  expect(shown.textContent).toBe("It waits for a sysadmin to give the GitHub App the permission to change workflow files. It goes on by itself after that.");
  expect(shown.textContent).not.toContain("needs you");
  expect(within(shown).queryAllByRole("button")).toHaveLength(0);
  expect(within(shown).queryAllByRole("link")).toHaveLength(0);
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

test("the watch banner and the status line show the same planner sentence", () => {
  const standing = standingOf("watching", "watching for new issues", "", null);
  show(standing);
  render(<MantineProvider theme={theme}><GoalStatusLine goal={{ standing } as Goal} /></MantineProvider>);
  expect(screen.getAllByText("Watching for new issues.")).toHaveLength(2);
  expect(screen.queryByRole("button")).toBeNull();
});

test("the status line offers no action even for a named need", () => {
  const standing = { ...standingOf("needs_you", "the plan is ready", "", "plan"), need: { action: "approve_plan", key: "approve_plan:g-1" } };
  render(<MantineProvider theme={theme}><GoalStatusLine goal={{ standing } as Goal} /></MantineProvider>);
  expect(screen.getByText("The plan is ready.")).toBeTruthy();
  expect(screen.queryByRole("button")).toBeNull();
});

test("a missing standing never turns into a guess from the watch", () => {
  const goal: Partial<Goal> = { status: "active", watch: { repos: [], since: "2026-12-01", stopped_at: null }, standing: null };
  render(<GoalStatusLine goal={goal as Goal} />);
  expect(screen.getByText("Status unavailable.")).toBeTruthy();
});

test("a fix that waits for its merge says so at the top, with the one button that merges it", async () => {
  // 2026-12-20: the line said the pull request "passed checks and review", never "merge", and had no button.
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({ id: "t-1", status: "ready" }), { status: 200, headers: { "Content-Type": "application/json" } })));
  const reason = "Muxxy's fix of the document waits for you to merge pull request #1858";
  const standing = { ...standingOf("needs_you", reason, "Once it merges, Muxxy reviews the document again.", "improve"), need: { action: "merge", key: "merge:t-1" } };

  show(standing, [{ action: "merge", key: "merge:t-1", task_id: "t-1", pr_url: "https://github.com/o/r/pull/1858", what: "PR #1858 passed checks and review." }]);

  const line = screen.getByTestId("goal-standing");
  expect(line.textContent).toContain("This goal needs you");
  expect(line.textContent).toContain(`${reason}. Once it merges, Muxxy reviews the document again.`);
  const buttons = within(screen.getByTestId("goal-standing-buttons"));
  expect(await buttons.findByRole("button", { name: "Merge pull request #1858" })).toBeTruthy();
});

test("a goal being planned says Muxxy writes its plan and what comes next, with nothing to press", () => {
  show(standingOf("held", "Muxxy is writing the plan", "It shows on the Plan tab when it is ready, for you to approve.", "plan"));

  const line = screen.getByTestId("goal-standing");
  expect(line.textContent).toContain("Muxxy is writing the plan. It shows on the Plan tab when it is ready, for you to approve.");
  expect(line.textContent).not.toContain("This goal needs you");
  expect(screen.queryByTestId("goal-standing-buttons")).toBeNull();
});

test("a plan that waits for its owner says so at the top, with a button that opens the Plan tab", () => {
  const what = "The plan is ready, with 2 new tasks. None of its tasks start until you approve it.";
  const standing: Standing = { ...standingOf("needs_you", what, "", "plan"), said: { text: what, raw: what, raw_by: "muxxy", kind: "goal_standing", wordings: {} }, need: { action: "approve_plan", key: "approve_plan:g-1" } };
  const opened: string[] = [];
  const open = (event: Event) => opened.push((event as CustomEvent<{ action: string }>).detail.action);
  window.addEventListener(OPEN_NEED, open);

  show(standing, [{ action: "approve_plan", key: "approve_plan:g-1", what }]);

  expect(screen.getByTestId("goal-standing").textContent).toContain(what);
  fireEvent.click(within(screen.getByTestId("goal-standing-buttons")).getByRole("button", { name: "Open the plan" }));
  expect(opened).toEqual(["approve_plan"]);
  window.removeEventListener(OPEN_NEED, open);
});
