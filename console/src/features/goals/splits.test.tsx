import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { expect, test } from "vitest";
import type { IssueProgress } from "../../api";
import { theme } from "../../theme";
import { GoalBoard, GoalGraph, columnOf, layout, standing } from "./GoalBoard";
import { failures } from "./GoalFailures";
import { HeldActions } from "./sizing";
import { originals } from "./splits";

const ref = (n: number) => `github:o/r#${n}`;

function issue(n: number, fields: Partial<IssueProgress> = {}): IssueProgress {
  return {
    ref: ref(n), title: `Issue ${n}`, repo: "o/r", state: "open", depends_on: [], refused_reason: null, task_id: null,
    task_status: null, task_status_reason: null, pr_url: null, pr_state: null, checks: null, ...fields,
  };
}

// What the planner says of a split issue whose parts run in its place (splits.view).
const SPLIT = { was_split: true, replaced: true, split_why: "It holds two separate changes" };
// Two originals that share a new issue: 1 became 11 and 12, and 2 became 12 and 13.
const FIRST = issue(1, { split_into: [ref(11), ref(12)], ...SPLIT });
const SECOND = issue(2, { split_into: [ref(12), ref(13)], ...SPLIT });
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

test("an open split issue is running only while a new issue is at work, and never needs attention for its split", () => {
  const before = [FIRST, part(11, null), part(12, "queued")];
  expect(column(FIRST, before)).toBe("queued");
  expect(column(FIRST, [FIRST, part(11, "running"), part(12, "queued")])).toBe("running");
  expect(column(FIRST, [FIRST, part(11, "queued", { pr_url: "https://github.com/o/r/pull/3", pr_state: "open" }), part(12, "queued")])).toBe("running");
  // Nothing is at work when one part is done or failed and the other waits.
  expect(column(FIRST, [FIRST, closed(11), part(12, "queued")])).toBe("queued");
  const failed = [FIRST, part(11, "failed"), part(12, "queued")];
  expect(column(FIRST, failed)).toBe("queued");
  expect(column(failed[1], failed)).toBe("attention");
  // Still open in its tracker with every part closed: done, as the planner counts it.
  expect(column(FIRST, [FIRST, closed(11), closed(12)])).toBe("done");
  // A part whose pull request merged is in Done before its tracker closes it, and so is the issue it came from.
  const merged = part(11, "running", { pr_url: "https://github.com/o/r/pull/3", pr_state: "merged" });
  expect(column(FIRST, [FIRST, merged, part(12, "closed")])).toBe("done");
  expect(column({ ...FIRST, state: "closed" }, before)).toBe("done");
});

test("an issue that waits on a split one is marked only when a new issue needs someone", () => {
  const waits = part(20, "blocked", { depends_on: [ref(1)] });
  expect(column(waits, [FIRST, part(11, "running"), part(12, "queued"), waits])).toBe("queued");
  expect(column(waits, [FIRST, part(11, "failed"), part(12, "queued"), waits])).toBe("attention");
  // Through every level of a split, and a cycle does not loop.
  const middle = issue(11, { split_into: [ref(21)], ...SPLIT });
  expect(column(waits, [FIRST, middle, part(12, "queued"), part(21, "failed"), waits])).toBe("attention");
  const back = issue(11, { split_into: [ref(1)], ...SPLIT });
  expect(column(waits, [FIRST, back, part(12, "queued"), waits])).toBe("queued");
});

test("an issue waiting on a split whose task was closed still shows what needs someone, unless that is set aside", () => {
  const ended = { ...FIRST, task_id: "t-1", task_status: "closed" };
  const waits = part(20, "blocked", { depends_on: [ref(1)] });
  const shown = [ended, part(11, "failed"), part(12, "queued"), waits];
  expect(column(waits, shown)).toBe("attention");
  const working = shown.filter((i) => i.ref !== ref(11));
  expect(layout(working, shown).column.get(waits.ref)).toBe("queued");
});

test("an issue both parts of a split were split into again counts once for each", () => {
  const again = (n: number) => issue(n, { ...SPLIT, split_into: [ref(21)] });
  const top = issue(1, { ...SPLIT, split_into: [ref(10)] });
  const middle = issue(10, { ...SPLIT, split_into: [ref(11), ref(12)] });
  expect(column(top, [top, middle, again(11), again(12), closed(21)])).toBe("done");
});

test("the page's list of failures leaves out a replaced issue, whose retry would repeat its parts' work", () => {
  const own = { ...FIRST, task_id: "t-1", task_status: "failed" };
  const bad = part(11, "failed");
  expect(failures([own, { ...own, task_status: "running", task_waiting_on: "budget" }, bad])).toEqual([bad]);
  const anyway = { ...own, replaced: false };
  expect(failures([anyway])).toEqual([anyway]);
});

test("a split with no record of what it became still gives its reason", () => {
  const old = issue(6, { was_split: true, replaced: true, held_reason: "split into #61, #62, which run in its place. It closes once they are done" });
  expect(column(old, [old])).toBe("queued");
  expect(standing(old, "queued", new Map([[old.ref, old]]))).toBe("Split: open");
  renderIn(<GoalBoard issues={[old]} tasks={{}} spend={{}} />);
  expect(screen.getByTestId("split-note").textContent).toBe("Split into #61, #62, which run in its place. It closes once they are done");
  expect(screen.queryByText(/Not started/)).toBeNull();
});

test("a closed issue that was held shows no gap, and all done is said only of the new issues", () => {
  const gone = issue(7, { state: "closed", held_reason: "it has no acceptance checks", missing: ["acceptance_checks"] });
  renderIn(<GoalBoard issues={[gone]} tasks={{}} spend={{}} />);
  expect(screen.queryByTestId("issue-gap")).toBeNull();
  const own = { ...FIRST, task_id: "t-1", task_status: "canceled", pr_state: "merged" as const };
  expect(standing(own, "done", new Map([[own.ref, own]]))).toBe("Split into 2: open");
});

test("an issue split again is running once work starts at any level, and a cycle does not loop", () => {
  const middle = issue(11, { split_into: [ref(21)], ...SPLIT });
  expect(column(FIRST, [FIRST, middle, part(12, "queued"), part(21, "queued")])).toBe("queued");
  expect(column(FIRST, [FIRST, middle, part(12, "queued"), part(21, "running")])).toBe("running");
  expect(column(FIRST, [FIRST, middle, closed(12), closed(21)])).toBe("done");
  const back = issue(11, { split_into: [ref(1)], ...SPLIT });
  expect(column(FIRST, [FIRST, back, part(12, "queued")])).toBe("queued");
});

test("a task closed when its issue was split does not make the issue done, and one at work keeps its place", () => {
  const parts = [part(11, "running"), part(12, "queued")];
  const ended = { ...FIRST, task_id: "t-1", task_status: "closed" };
  expect(column(ended, [ended, ...parts])).toBe("running");
  const own = { ...FIRST, task_id: "t-1", task_status: "running" };
  expect(column(own, [own, part(11, "queued"), part(12, "queued")])).toBe("running");
  // The planner asks nothing about a replaced issue, whatever its own task is: the page says the same.
  for (const asks of [{ task_status: "failed" }, { task_status: "review_unresolved" }, { task_status: "running", task_waiting_on: "budget" }]) {
    const left = { ...FIRST, task_id: "t-1", ...asks };
    expect(column(left, [left, ...parts])).toBe("running");
    expect(standing(left, "running", new Map([[left.ref, left]]))).toBe("Split into 2: open");
  }
  // Run anyway made its own task count again.
  const anyway = { ...FIRST, replaced: false, task_id: "t-1", task_status: "failed" };
  expect(column(anyway, [anyway, ...parts])).toBe("attention");
});

test("a part listed elsewhere on the page still counts", () => {
  const all = [FIRST, closed(11), closed(12)];
  expect(layout([FIRST], all).column.get(FIRST.ref)).toBe("done");
});

test("a held issue, and a split that has made no issues yet, are not split", () => {
  const held = issue(3, { held_reason: "sized large: it spans two services", size: "large", split_into: [], was_split: false, replaced: false });
  expect(column(held, [held])).toBe("attention");
  renderIn(<GoalBoard issues={[held]} tasks={{}} spend={{}} actions={(i) => <HeldActions goalId="g-1" label={null} issue={i} onChanged={() => undefined} />} />);
  const card = within(screen.getByTestId("column-attention"));
  expect(card.getByTestId("held-reason").textContent).toContain("Not started: too large for one task");
  expect(card.getByRole("button", { name: "Split" })).toBeTruthy();
  expect(screen.queryByTestId("split-note")).toBeNull();
});

test("it says too large only when the planner says size was the reason", () => {
  const large = issue(4, { ...SPLIT, split_into: [ref(41)], split_for_size: true, split_why: null });
  renderIn(<GoalBoard issues={[large]} tasks={{}} spend={{}} />);
  expect(screen.getByTestId("split-note").textContent).toBe("Too large. Split into o/r#41");
  expect(screen.queryByRole("button", { name: "Why" })).toBeNull();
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
  // The card's own issue link, as well as those in its note.
  for (const link of screen.getAllByRole("link", { name: "o/r#1" })) fireEvent.keyDown(link, { key: "Enter" });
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
  const middle = issue(11, { split_into: [ref(21)], ...SPLIT });
  const { depth } = layout([part(21, "queued"), middle, FIRST, part(12, "queued", { depends_on: [ref(21)] })]);
  expect([ref(1), ref(11), ref(21), ref(12)].map((r) => depth.get(r))).toEqual([0, 1, 2, 3]);
  expect(layout([issue(1, { ...SPLIT, split_into: [ref(2)] }), issue(2, { ...SPLIT, split_into: [ref(1)] })]).depth.size).toBe(2);
});
