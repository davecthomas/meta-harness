// Created by the meta-harness in run t-e5c6346d9d97:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { expect, test, vi } from "vitest";
import type { IssueProgress } from "../../api";
import { theme } from "../../theme";
import { GoalBoard, GoalGraph } from "./GoalBoard";
import { SplitNote } from "./SplitNote";
import { IssueOpensProvider } from "./IssueOpens";

function row(n: number, fields: Partial<IssueProgress> = {}): IssueProgress {
  return {
    ref: `github:o/r#${n}`, repo: "o/r", state: "open", depends_on: [], refused_reason: null, task_id: `t-${n}`, task_status: "queued",
    task_status_reason: null, pr_url: null, pr_state: null, checks: null, column: "queued", title: `Issue ${n}`,
    opens: { kind: "task", task_id: `t-${n}` }, ...fields,
  } as IssueProgress;
}

// #1 was split into #2 (with a task) and #3 (none yet). #4 has no task and waits for #5.
const ISSUES = [
  row(1, { task_id: null, was_split: true, split_into: ["github:o/r#2", "github:o/r#3"], card: false, opens: { kind: "parts", parts: [{ ref: "github:o/r#2", task_id: "t-2" }, { ref: "github:o/r#3", task_id: null }] } }),
  row(2),
  row(3, { task_id: null, opens: { kind: "waiting", why: "Waiting for its turn", waits_for: [] } }),
  row(4, { task_id: null, depends_on: ["github:o/r#5"], opens: { kind: "waiting", why: "It waits for #5 to finish.", waits_for: ["github:o/r#5"] } }),
  row(5),
] as IssueProgress[];

function renderIn(element: React.ReactElement) {
  return render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/goals/g-1"]}>
        <Routes>
          <Route path="/goals/:goalId" element={element} />
          <Route path="/tasks/:taskId" element={<p>task page</p>} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
}

test("a card with a task opens its task", async () => {
  renderIn(<GoalBoard issues={ISSUES} tasks={{}} spend={{}} />);
  fireEvent.click(screen.getByRole("link", { name: "Open task Issue 2" }));
  expect(await screen.findByText("task page")).toBeTruthy();
});

test("a queued card opens the waiting panel with its reason and what it waits for, and its key still links to the tracker", () => {
  renderIn(<GoalBoard issues={ISSUES} tasks={{}} spend={{}} />);
  const card = screen.getAllByTestId("issue-card").find((c) => c.textContent?.includes("Issue 4"))!;
  expect(within(card).getByText("o/r#4").getAttribute("href")).toBe("https://github.com/o/r/issues/4");
  fireEvent.click(within(card).getByRole("button", { name: "Show why there is no task for Issue 4" }));
  const panel = within(screen.getByRole("dialog"));
  expect(panel.getByText("It waits for #5 to finish.")).toBeTruthy();
  expect(panel.getByText("It waits for:")).toBeTruthy();
  expect(panel.getByText("o/r#5").getAttribute("href")).toBe("https://github.com/o/r/issues/5");
});

test("a part's Split from link opens the parts panel, with a link to each part's task", async () => {
  const parts = ISSUES.map((i) => (i.ref.endsWith("#2") ? { ...i } : i));
  renderIn(<GoalBoard issues={parts.filter((i) => i.card !== false)} all={parts} tasks={{}} spend={{}} />);
  const card = screen.getAllByTestId("issue-card").find((c) => c.textContent?.includes("Issue 2"))!;
  fireEvent.click(within(card).getByRole("button", { name: "o/r#1" }));
  const panel = within(screen.getByRole("dialog"));
  expect(panel.getByText("Issue 3")).toBeTruthy();
  expect(panel.getByText("(no task yet)")).toBeTruthy();
  const link = panel.getByRole("link", { name: "Issue 2" });
  expect(link.getAttribute("href")).toBe("/tasks/t-2");
  fireEvent.click(link);
  expect(await screen.findByText("task page")).toBeTruthy();
});

test("a Graph box opens its place on a click and on Enter", async () => {
  renderIn(<GoalGraph issues={ISSUES} tasks={{}} />);
  const split = screen.getByRole("button", { name: "Show the parts of Issue 1" });
  fireEvent.click(split);
  expect(within(screen.getByRole("dialog")).getByRole("link", { name: "Issue 2" }).getAttribute("href")).toBe("/tasks/t-2");
  fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
  const queued = screen.getByRole("button", { name: "Show why there is no task for Issue 3" });
  fireEvent.keyDown(queued, { key: "Enter" });
  expect((await screen.findAllByText("Waiting for its turn.")).length).toBeGreaterThan(0);
});

// What moves an issue with no task next is the planner's one answer (planner/issue_standing.py), served in `opens`.
const PLANNED = "Muxxy is planning this issue. It runs once its plan is approved.";
// A sentence as the planner serves it (said.py stated).
const served = (text: string) => ({ text, raw: text, raw_by: "muxxy", kind: null, wordings: { "casual.low": text }, refs: [] });
const planned = (n: number, opens: object, fields: Partial<IssueProgress> = {}) =>
  row(n, {
    task_id: null, task_status: null, column: "running", shown: "planning", says: "Muxxy is planning this issue",
    opens: { kind: "waiting", said: served(PLANNED), why: "The card's line", run: null, waits_for: [], need_key: null, ...opens }, ...fields,
  } as Partial<IssueProgress>);
const openPanel = (n: number) => {
  fireEvent.click(screen.getByRole("button", { name: `Show why there is no task for Issue ${n}` }));
  return within(screen.getByRole("dialog"));
};

test("the panel of an issue being planned says the hold's own sentence and links the run that plans it", () => {
  // #7 was given to an earlier planning run, #8 to a later one and #9 to none yet.
  renderIn(<GoalBoard issues={[planned(7, { run: "t-plan-1" }), planned(8, { run: "t-plan-2" }), planned(9, {})]} tasks={{}} spend={{}} />);
  expect(within(screen.getByTestId("column-running")).getAllByTestId("issue-card")).toHaveLength(3);

  const panel = openPanel(7);
  expect(panel.getByText(PLANNED)).toBeTruthy();
  expect(panel.getByRole("link", { name: "Open its planning run" }).getAttribute("href")).toBe("/tasks/t-plan-1");
  fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
  expect(openPanel(8).getByRole("link", { name: "Open its planning run" }).getAttribute("href")).toBe("/tasks/t-plan-2");
  fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
  expect(openPanel(9).queryByRole("link", { name: "Open its planning run" })).toBeNull();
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
