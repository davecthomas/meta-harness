// Created by the meta-harness in run t-e5c6346d9d97:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { expect, test, vi } from "vitest";
import type { IssueProgress } from "../../api";
import { theme } from "../../theme";
import { GoalBoard } from "./GoalBoard";
import { SplitNote } from "./SplitNote";
import { IssueOpensProvider } from "./IssueOpens";

function row(n: number, fields: Partial<IssueProgress> = {}): IssueProgress {
  return {
    ref: `github:o/r#${n}`, repo: "o/r", state: "open", depends_on: [], refused_reason: null, task_id: `t-${n}`, task_status: "queued",
    task_status_reason: null, pr_url: null, pr_state: null, checks: null, column: "queued", title: `Issue ${n}`,
    opens: { kind: "task", to: `/tasks/t-${n}`, task_id: `t-${n}` }, ...fields,
  } as IssueProgress;
}

// #1 was split into #2 (with a task), #3 (not started) and #6 (being planned). #4 has not started and waits for #5.
const ISSUES = [
  row(1, { task_id: null, was_split: true, split_into: ["github:o/r#2", "github:o/r#3", "github:o/r#6"], card: false, opens: { kind: "parts", to: null, parts: [
    { ref: "github:o/r#2", to: "/tasks/t-2", task_id: "t-2" }, { ref: "github:o/r#3", to: null, task_id: null }, { ref: "github:o/r#6", to: "/tasks/t-plan?issue=github%3Ao%2Fr%236", task_id: null },
  ] } }),
  row(2),
  row(3, { task_id: null, opens: { kind: "waiting", to: null, why: "Waiting for its turn", waits_for: [] } }),
  row(4, { task_id: null, depends_on: ["github:o/r#5"], opens: { kind: "waiting", to: null, why: "It waits for #5 to finish.", waits_for: ["github:o/r#5"] } }),
  row(5),
  row(6, { task_id: null, opens: { kind: "waiting", to: "/tasks/t-plan?issue=github%3Ao%2Fr%236", why: "Muxxy is planning this issue.", run: "t-plan", waits_for: [] } }),
] as IssueProgress[];

// The task page, as the address it was opened at.
function TaskPlace() {
  const { pathname, search, hash } = useLocation();
  return <p data-testid="task-page">{pathname + search + hash}</p>;
}

function renderIn(element: React.ReactElement) {
  return render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/goals/g-1"]}>
        <Routes>
          <Route path="/goals/:goalId" element={element} />
          <Route path="/tasks/:taskId" element={<TaskPlace />} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
}

// A ref's "#" must reach the task's page inside its query: left as it is, it would cut the address short there.
test.each<[string, Partial<IssueProgress>, string]>([
  ["a build", {}, "/tasks/t-2"],
  ["a planning run and no build yet", { task_id: null, opens: { kind: "waiting", to: "/tasks/t-plan?issue=github%3Ao%2Fr%232", why: "Muxxy is planning it.", run: "t-plan", waits_for: [] } }, "/tasks/t-plan?issue=github%3Ao%2Fr%232"],
  ["a new plan after a build", { task_id: null, opens: { kind: "task", to: "/tasks/t-built", task_id: "t-built" } }, "/tasks/t-built"],
  ["a build, from a planner that serves no page", { opens: { kind: "task", task_id: "t-2" } }, "/tasks/t-2"],
])("the card of an issue with %s opens the page the planner names, and no panel", async (_, fields, at) => {
  renderIn(<GoalBoard issues={[row(2, fields)]} tasks={{}} spend={{}} />);
  expect(screen.queryByRole("button", { name: /Issue 2/ })).toBeNull();
  fireEvent.click(screen.getByRole("link", { name: "Open task Issue 2" }));
  expect((await screen.findByTestId("task-page")).textContent).toBe(at);
});

test("the card of an issue that has not started, from a planner that serves no page, opens the panel", () => {
  renderIn(<GoalBoard issues={[row(3, { task_id: null, opens: { kind: "waiting", why: "Waiting for its turn", run: "t-plan", waits_for: [] } })]} tasks={{}} spend={{}} />);
  expect(openPanel(3).getByText("Waiting for its turn.")).toBeTruthy();
});

test("the card of an issue that has not started opens the panel, which says so, with its reason and what it waits for, and its key still links to the tracker", () => {
  renderIn(<GoalBoard issues={ISSUES} tasks={{}} spend={{}} />);
  const card = screen.getAllByTestId("issue-card").find((c) => c.textContent?.includes("Issue 4"))!;
  expect(within(card).getByText("o/r#4").getAttribute("href")).toBe("https://github.com/o/r/issues/4");
  fireEvent.click(within(card).getByRole("button", { name: "Show why there is no task for Issue 4" }));
  const panel = within(screen.getByRole("dialog"));
  expect(panel.getByRole("heading", { name: "o/r#4 has not started" })).toBeTruthy();
  expect(panel.queryByRole("link", { name: "Open task" })).toBeNull();
  expect(panel.getByText("It waits for #5 to finish.")).toBeTruthy();
  expect(panel.getByText("It waits for:")).toBeTruthy();
  expect(panel.getByText("o/r#5").getAttribute("href")).toBe("https://github.com/o/r/issues/5");
});

test("a part's Split from link opens the parts panel, with a link to where each part's card goes", async () => {
  const parts = ISSUES.map((i) => (i.ref.endsWith("#2") ? { ...i } : i));
  renderIn(<GoalBoard issues={parts.filter((i) => i.card !== false)} all={parts} tasks={{}} spend={{}} />);
  const card = screen.getAllByTestId("issue-card").find((c) => c.textContent?.includes("Issue 2"))!;
  fireEvent.click(within(card).getByRole("button", { name: "o/r#1" }));
  const panel = within(screen.getByRole("dialog"));
  expect(panel.getByText("Issue 3").textContent).toContain("Issue 3 (not started)");
  expect(panel.getAllByText("(not started)")).toHaveLength(1);
  // A part being planned has no task of its own, and its page is its planning run's.
  expect(panel.getByRole("link", { name: "Issue 6" }).getAttribute("href")).toBe("/tasks/t-plan?issue=github%3Ao%2Fr%236");
  const link = panel.getByRole("link", { name: "Issue 2" });
  expect(link.getAttribute("href")).toBe("/tasks/t-2");
  fireEvent.click(link);
  expect((await screen.findByTestId("task-page")).textContent).toBe("/tasks/t-2");
});

// What moves an issue with no task next is the planner's one answer (planner/issue_standing.py), served in `opens`.
const PLANNED = "Muxxy is planning this issue. It runs once its plan is approved.";
// A sentence as the planner serves it (said.py stated).
const served = (text: string) => ({ text, raw: text, raw_by: "muxxy", kind: null, wordings: { "casual.low": text }, refs: [] });
const planned = (n: number, opens: object, fields: Partial<IssueProgress> = {}) =>
  row(n, {
    task_id: null, task_status: null, column: "running", shown: "planning", says: "Muxxy is planning this issue",
    opens: { kind: "waiting", to: null, said: served(PLANNED), why: "The card's line", run: null, waits_for: [], need_key: null, ...opens }, ...fields,
  } as Partial<IssueProgress>);
const openPanel = (n: number) => {
  fireEvent.click(screen.getByRole("button", { name: `Show why there is no task for Issue ${n}` }));
  return within(screen.getByRole("dialog"));
};

test("the panel of an issue no run plans yet says the hold's own sentence, or that Muxxy has not started it", () => {
  renderIn(<GoalBoard issues={[planned(7, {}), planned(8, { said: null, why: "" })]} tasks={{}} spend={{}} />);
  expect(openPanel(7).getByText(PLANNED)).toBeTruthy();
  fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
  expect(openPanel(8).getByText("Muxxy hasn't started this issue yet.")).toBeTruthy();
});

test("the panel offers the button of the need its issue waits on, from the one list of needs", async () => {
  const need = { key: "approve_plan:g-1", action: "approve_plan", what: "The plan waits for you.", asks: "Approve the plan", title: "", ref: "", since: "", goal_id: "g-1", goal: "", label: "" };
  vi.stubGlobal("fetch", (url: string) =>
    Promise.resolve(new Response(JSON.stringify(url === "/v1/needs" ? { needs: [need], waiting: [], informs: [] } : { goals: [], tasks: [] }), { status: 200, headers: { "Content-Type": "application/json" } })),
  );
  renderIn(<GoalBoard issues={[planned(7, { need_key: need.key }), planned(8, { need_key: "another" })]} tasks={{}} spend={{}} />);

  expect(await openPanel(7).findByRole("button", { name: "Approve the plan" })).toBeTruthy();
  fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
  // A need the list no longer holds offers nothing.
  expect(openPanel(8).queryByRole("button", { name: "Approve the plan" })).toBeNull();
  vi.unstubAllGlobals();
});

test("a large issue Muxxy splits itself says so on its card, and explains no button it does not offer", () => {
  const text = "This issue is too large for one pull request. Muxxy splits it into smaller issues next.";
  const large = { size: "large", size_reasons: ["22 files"], split: ["Titles", "Labels"], held_reason: "sized large", held_said: served(text) } as Partial<IssueProgress>;
  renderIn(<GoalBoard issues={[planned(7, {}, { ...large, held_buttons: [] }), planned(8, {}, { ...large, held_buttons: ["split", "run_anyway"] })]} tasks={{}} spend={{}} />);
  const [itself, asks] = screen.getAllByTestId("held-reason").map((held) => held.textContent);
  expect(itself).toContain(text);
  expect(itself).not.toContain("Split creates those");
  expect(asks).toContain("Split creates those");
});

test("a split note without a panel keeps its tracker links", () => {
  renderIn(
    <IssueOpensProvider issues={[]}>
      <SplitNote issue={ISSUES[1]} from={["github:o/r#1"]} />
    </IssueOpensProvider>,
  );
  expect(screen.getByText("o/r#1").getAttribute("href")).toBe("https://github.com/o/r/issues/1");
});
