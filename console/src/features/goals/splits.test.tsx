import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { expect, test } from "vitest";
import type { IssueProgress } from "../../api";
import { theme } from "../../theme";
import { GoalBoard, GoalGraph, columnOf, layout, standing } from "./GoalBoard";
import { HeldActions } from "./sizing";
import { originals, tooLarge, wasSplit, whySplit } from "./splits";

const ref = (n: number) => `github:o/r#${n}`;

function issue(n: number, fields: Partial<IssueProgress> = {}): IssueProgress {
  return {
    ref: ref(n), title: `Issue ${n}`, repo: "o/r", state: "open", depends_on: [], refused_reason: null, task_id: null,
    task_status: null, task_status_reason: null, pr_url: null, pr_state: null, checks: null, ...fields,
  };
}

const PLAN = "the plan split it into 2 smaller tasks, which run in its place: It holds two separate changes";
// Two originals that share a new issue: 1 became 11 and 12, and 2 became 12 and 13.
const FIRST = issue(1, { split_into: [ref(11), ref(12)], held_reason: PLAN });
const SECOND = issue(2, { split_into: [ref(12), ref(13)], held_reason: PLAN });
const part = (n: number, status: string | null, fields: Partial<IssueProgress> = {}) =>
  issue(n, { task_id: status ? `t-${n}` : null, task_status: status, ...fields });
const closed = (n: number) => part(n, "closed", { state: "closed" });

const column = (one: IssueProgress, all: IssueProgress[]) => columnOf(one, new Map(all.map((i) => [i.ref, i])));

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

test("a new issue names every issue it was split from", () => {
  const from = originals([FIRST, SECOND, part(12, "queued")]);
  expect(from.get(ref(12))).toEqual([ref(1), ref(2)]);
  expect(from.get(ref(11))).toEqual([ref(1)]);
  expect(from.get(ref(1))).toBeUndefined();
});

test("an open split issue is queued, then running, then done, and never needs attention for its split", () => {
  const before = [FIRST, part(11, null), part(12, "queued")];
  expect(column(FIRST, before)).toBe("queued");
  expect(column(FIRST, [FIRST, part(11, "running"), part(12, "queued")])).toBe("running");
  expect(column(FIRST, [FIRST, closed(11), part(12, "queued")])).toBe("running");
  const failed = [FIRST, part(11, "failed"), part(12, "queued")];
  expect(column(FIRST, failed)).toBe("running");
  expect(column(failed[1], failed)).toBe("attention");
  // Still open in its tracker with every part closed: done, as the planner counts it.
  expect(column(FIRST, [FIRST, closed(11), closed(12)])).toBe("done");
  expect(column({ ...FIRST, state: "closed" }, before)).toBe("done");
});

test("an issue that waits on a split one is not marked for the split", () => {
  const waits = part(20, "blocked", { depends_on: [ref(1)] });
  expect(column(waits, [FIRST, part(11, "running"), part(12, "queued"), waits])).toBe("queued");
});

test("an issue split again is running once work starts at any level, and a cycle does not loop", () => {
  const middle = issue(11, { split_into: [ref(21)], held_reason: PLAN });
  expect(column(FIRST, [FIRST, middle, part(12, "queued"), part(21, "queued")])).toBe("queued");
  expect(column(FIRST, [FIRST, middle, part(12, "queued"), part(21, "running")])).toBe("running");
  const back = issue(11, { split_into: [ref(1)], held_reason: PLAN });
  expect(column(FIRST, [FIRST, back, part(12, "queued")])).toBe("queued");
});

test("a task closed when its issue was split does not make the issue done, and one at work keeps its place", () => {
  const parts = [part(11, "running"), part(12, "queued")];
  const ended = { ...FIRST, task_id: "t-1", task_status: "closed" };
  expect(column(ended, [ended, ...parts])).toBe("running");
  const failed = { ...FIRST, task_id: "t-1", task_status: "failed" };
  expect(column(failed, [failed, ...parts])).toBe("attention");
});

test("a part listed elsewhere on the page still counts", () => {
  const all = [FIRST, closed(11), closed(12)];
  expect(layout([FIRST], all).column.get(FIRST.ref)).toBe("done");
});

test("a held issue, and a split that has made no issues yet, are not split", () => {
  const held = issue(3, { held_reason: "sized large: it spans two services", size: "large", split_into: [] });
  expect(wasSplit(held)).toBe(false);
  expect(column(held, [held])).toBe("attention");
  renderIn(<GoalBoard issues={[held]} tasks={{}} spend={{}} actions={(i) => <HeldActions goalId="g-1" label={null} issue={i} onChanged={() => undefined} />} />);
  const card = within(screen.getByTestId("column-attention"));
  expect(card.getByTestId("held-reason").textContent).toContain("Not started: too large for one task");
  expect(card.getByRole("button", { name: "Split" })).toBeTruthy();
  expect(screen.queryByTestId("split-note")).toBeNull();
});

test("it says too large only when size was the reason, and gives the recorded reason", () => {
  expect(tooLarge(FIRST)).toBe(false);
  expect(tooLarge({ ...FIRST, size: "large" })).toBe(false);
  expect(whySplit(FIRST)).toBe("It holds two separate changes");
  const large = issue(4, { split_into: [ref(41), ref(42)], held_reason: "split into #41, #42, which run in its place. It closes once they are done", size: "large", size_reasons: ["It spans two services."] });
  expect(tooLarge(large)).toBe(true);
  expect(whySplit(large)).toBe("It spans two services.");
  expect(whySplit({ ...large, size: null })).toBeNull();
});

test("the board says what was split into what on a finished goal, and never that a closed issue has not started", () => {
  const all = [
    { ...FIRST, state: "closed" }, { ...SECOND, state: "closed" }, closed(11), closed(12), closed(13),
    issue(5, { state: "closed", held_reason: "sized large: it spans two services", size: "large" }),
  ];
  renderIn(<GoalBoard issues={all} tasks={{}} spend={{}} />);
  const done = within(screen.getByTestId("column-done"));
  expect(screen.queryByText(/Not started/)).toBeNull();
  const notes = done.getAllByTestId("split-note").map((n) => n.textContent);
  expect(notes).toEqual(expect.arrayContaining([
    "Split into o/r#11 and o/r#12 · Why", "Split into o/r#12 and o/r#13 · Why", "Split from o/r#1 and o/r#2",
  ]));

  // Why opens the reason and not the card's task.
  fireEvent.click(done.getAllByRole("button", { name: "Why" })[0]);
  expect(done.getByText("It holds two separate changes")).toBeTruthy();
});

test("Enter on a link or Why in a card stays on the goal's page", () => {
  const ended = { ...FIRST, task_id: "t-1", task_status: "closed" };
  renderIn(<GoalBoard issues={[ended, part(11, "running")]} tasks={{}} spend={{}} />);
  fireEvent.keyDown(screen.getByRole("button", { name: "Why" }), { key: "Enter" });
  fireEvent.keyDown(screen.getAllByRole("link", { name: "o/r#12" })[0], { key: "Enter" });
  expect(screen.queryByText("task page")).toBeNull();
});

test("a split issue's standing says how many it became and whether it is open", () => {
  const byRef = new Map([[FIRST.ref, FIRST]]);
  expect(standing(FIRST, "running", byRef)).toBe("Split into 2: open");
  expect(standing(FIRST, "done", byRef)).toBe("Split into 2: all done");
  expect(standing({ ...FIRST, state: "closed" }, "done", byRef)).toBe("Split into 2: closed");
});

test("the graph draws each split as a dashed arrow, and an issue with two originals once", () => {
  const all = [FIRST, SECOND, part(11, "queued"), part(12, "queued"), part(13, "queued"), issue(5)];
  renderIn(<GoalGraph issues={all} tasks={{}} />);
  expect(screen.getAllByTestId(`node-${ref(12)}`)).toHaveLength(1);
  for (const [from, to] of [[1, 11], [1, 12], [2, 12], [2, 13]]) {
    expect(screen.getByTestId(`split-${ref(from)}-${ref(to)}`).getAttribute("stroke-dasharray")).toBeTruthy();
  }
  expect(screen.getByTestId(`node-${ref(1)}`).textContent).toContain("Split into 2: open");
  expect(screen.getByTestId(`node-${ref(1)}`).textContent).toContain("It holds two separate changes");
  expect(screen.getByTestId(`node-${ref(12)}`).textContent).toContain("Split from o/r#1 and o/r#2");
  expect(screen.getByTestId(`node-${ref(5)}`)).toBeTruthy();
  // With no issue waiting on another, the legend names only the dashed arrow.
  expect(screen.getByTestId("graph-legend").textContent).toContain("split into");
  expect(screen.getByTestId("graph-legend").textContent).not.toContain("waits on it.");
});

test("the graph puts a new issue to the right of its originals at every level, and a cycle does not loop", () => {
  const middle = issue(11, { split_into: [ref(21)], held_reason: PLAN });
  const { depth } = layout([part(21, "queued"), middle, FIRST, part(12, "queued", { depends_on: [ref(21)] })]);
  expect([ref(1), ref(11), ref(21), ref(12)].map((r) => depth.get(r))).toEqual([0, 1, 2, 3]);
  expect(layout([issue(1, { split_into: [ref(2)] }), issue(2, { split_into: [ref(1)] })]).depth.size).toBe(2);
});
