import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { expect, test } from "vitest";
import type { IssueProgress, Task } from "../../api";
import { theme } from "../../theme";
import { GoalBoard, GoalGraph, GoalProgress, columnOf, layout, standing, type Column } from "./GoalBoard";
import { BOX_BORDER_WIDTH, boxBackgrounds, boxBorderColors, contrast } from "../../components/boxBorder";

// A "#rrggbb" color as the browser reports a style that was set to it.
const rgb = (hex: string) => `rgb(${[1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16)).join(", ")})`;

function issue(n: number, fields: Partial<IssueProgress> = {}): IssueProgress {
  return {
    ref: `github:o/r#${n}`,
    repo: "o/r",
    state: "open",
    depends_on: [],
    refused_reason: null,
    task_id: `t-${n}`,
    task_status: "queued",
    task_status_reason: null,
    pr_url: null,
    pr_state: null,
    checks: null,
    ...fields,
  };
}

function task(n: number, title: string): Task {
  return {
    id: `t-${n}`, external_ref: `github:o/r#${n}`, repo: "o/r", task_type: "bug", title, status: "running", status_reason: null,
    cancel_requested: false, goal_id: "g-1", pr_url: null, acceptance_checks: [], created_at: "", updated_at: "",
  };
}

const ISSUES = [
  issue(1, { task_status: "queued" }),
  issue(2, { task_status: "running" }),
  issue(3, { task_status: "running", pr_url: "https://github.com/o/r/pull/30", pr_state: "open", checks: { head_sha: "a", state: "passed", failed: [] } }),
  issue(4, { task_status: "closed", pr_url: "https://github.com/o/r/pull/40", pr_state: "merged", state: "closed" }),
  issue(5, { task_status: "failed" }),
  issue(6, { task_status: "blocked", depends_on: ["github:o/r#5"] }),
  issue(7, { task_status: "running", pr_url: "https://github.com/o/r/pull/70", pr_state: "open", checks: { head_sha: "b", state: "failed", failed: ["lint"] } }),
  issue(8, { task_id: null, task_status: null, refused_reason: "no acceptance checks" }),
];

test("each issue goes to the column its task, pull request and dependencies put it in", () => {
  const byRef = new Map(ISSUES.map((i) => [i.ref, i]));
  expect(ISSUES.map((i) => columnOf(i, byRef))).toEqual([
    "queued", "running", "review", "done", "attention", "attention", "attention", "attention",
  ]);
});

test("the dependency depth counts the longest chain to an issue, and a cycle does not loop", () => {
  const chain = [issue(1), issue(2, { depends_on: ["github:o/r#1"] }), issue(3, { depends_on: ["github:o/r#2", "github:o/r#1"] })];
  expect([...layout(chain).depth.values()]).toEqual([0, 1, 2]);
  const cycle = [issue(1, { depends_on: ["github:o/r#2"] }), issue(2, { depends_on: ["github:o/r#1"] })];
  expect(layout(cycle).depth.size).toBe(2);
});

function renderIn(element: React.ReactElement, scheme: "light" | "dark" = "light") {
  return render(
    <MantineProvider theme={theme} forceColorScheme={scheme}>
      <MemoryRouter initialEntries={["/goals/g-1"]}>
        <Routes>
          <Route path="/goals/:goalId" element={element} />
          <Route path="/tasks/:taskId" element={<p>task page</p>} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
}

test("the board shows each card in its column with its task, cost and pull request, and a card opens its task", async () => {
  renderIn(<GoalBoard issues={ISSUES} tasks={{ "t-3": task(3, "Fix the crash") }} spend={{ "t-3": 1.25 }} />);

  const review = screen.getByTestId("column-review");
  expect(within(review).getByText("Fix the crash")).toBeTruthy();
  expect(within(review).getByText("$1.25")).toBeTruthy();
  expect(within(review).getByText("#30").getAttribute("href")).toBe("https://github.com/o/r/pull/30");
  expect(within(screen.getByTestId("column-attention")).getByText("no acceptance checks")).toBeTruthy();

  fireEvent.click(within(review).getByText("Fix the crash"));
  expect(await screen.findByText("task page")).toBeTruthy();
});

test("the graph draws the order of work, says each issue's standing in words, and explains itself", () => {
  renderIn(<GoalGraph issues={ISSUES} tasks={{}} />);
  expect(screen.getByTestId("node-github:o/r#4").getAttribute("data-column")).toBe("done");
  expect(screen.getByTestId("node-github:o/r#6").getAttribute("data-column")).toBe("attention");
  expect(screen.getByTestId("graph-legend").textContent).toContain("An arrow points from an issue to one that waits on it.");
  expect(screen.getByTestId("node-github:o/r#4").textContent).toContain("Done");
});

for (const scheme of ["light", "dark"] as const) {
  test(`${scheme}: every card and node has the shared border, colored only for done and needs-you work, at 3:1 or more`, () => {
    const colors = boxBorderColors[scheme];
    const { unmount } = renderIn(<GoalBoard issues={ISSUES} tasks={{}} spend={{}} />, scheme);
    const cards = screen.getAllByTestId("issue-card");
    expect(cards).toHaveLength(ISSUES.length);
    for (const card of cards) {
      expect(card.style.borderWidth).toBe(`${BOX_BORDER_WIDTH}px`);
      expect(card.style.borderStyle).toBe("solid");
      expect(card.style.borderColor).toBe(rgb(colors.neutral));
      for (const bg of boxBackgrounds[scheme]) expect(contrast(card.style.borderColor, bg)).toBeGreaterThanOrEqual(3);
    }
    unmount();

    renderIn(<GoalGraph issues={ISSUES} tasks={{}} />, scheme);
    // The graph colors done work and work that needs the owner; the rest is neutral.
    const expected: Record<Column, keyof typeof colors> = { queued: "neutral", running: "neutral", review: "neutral", done: "teal", attention: "red" };
    const seen = new Set<string>();
    for (const i of ISSUES) {
      const node = screen.getByTestId(`node-${i.ref}`);
      const column = node.getAttribute("data-column") as Column;
      seen.add(column);
      const rect = node.querySelector("rect")!;
      expect(rect.getAttribute("stroke-width")).toBe(String(BOX_BORDER_WIDTH));
      expect(rect.getAttribute("stroke")).toBe(colors[expected[column]]);
      for (const bg of boxBackgrounds[scheme]) expect(contrast(rect.getAttribute("stroke")!, bg)).toBeGreaterThanOrEqual(3);
      // The stroke is drawn inside the node, so no edge of the picture cuts it off.
      expect(Number(rect.getAttribute("x"))).toBe(BOX_BORDER_WIDTH / 2);
      expect(Number(rect.getAttribute("y"))).toBe(BOX_BORDER_WIDTH / 2);
    }
    expect(seen).toEqual(new Set(["queued", "running", "review", "done", "attention"]));
  });
}

test("a card or node that opens its task has the strong border under the pointer, at the same width", () => {
  renderIn(<GoalBoard issues={ISSUES} tasks={{}} spend={{}} />);
  const card = within(screen.getByTestId("column-queued")).getByTestId("issue-card");
  expect(card.className).toContain("mantine-focus-auto");
  fireEvent.mouseEnter(card);
  expect(card.style.borderColor).toBe(rgb(boxBorderColors.light.strong));
  expect(card.style.borderWidth).toBe(`${BOX_BORDER_WIDTH}px`);
  fireEvent.mouseLeave(card);
  expect(card.style.borderColor).toBe(rgb(boxBorderColors.light.neutral));
});

test("a node under the pointer has the strong border, and a done node keeps its color", () => {
  renderIn(<GoalGraph issues={ISSUES} tasks={{}} />);
  const queued = screen.getByTestId("node-github:o/r#1");
  fireEvent.mouseEnter(queued);
  expect(queued.querySelector("rect")!.getAttribute("stroke")).toBe(boxBorderColors.light.strong);
  const done = screen.getByTestId("node-github:o/r#4");
  fireEvent.mouseEnter(done);
  expect(done.querySelector("rect")!.getAttribute("stroke")).toBe(boxBorderColors.light.teal);
  expect(done.querySelector("rect")!.getAttribute("stroke-width")).toBe(String(BOX_BORDER_WIDTH));
});

test("a goal whose issues do not depend on each other says there is no order to draw", () => {
  const independent = ISSUES.map((i) => ({ ...i, depends_on: [] }));
  renderIn(<GoalGraph issues={independent} tasks={{}} />);
  expect(screen.getByTestId("graph-no-order").textContent).toContain("No issue here waits on another or was split into others here");
  expect(screen.queryByTestId("graph-legend")).toBeNull();
});

test("an issue's standing names what it waits for or what it needs", () => {
  const byRef = new Map(ISSUES.map((i) => [i.ref, i]));
  const failed = { ...ISSUES[0], task_status: "failed", depends_on: [] };
  expect(standing(failed, "attention", byRef)).toBe("Needs you: failed, retry it");
  // On a goal that is over, the same issue is said as what it was left as: nothing is asked of anyone.
  expect(standing(failed, "attention", byRef, true)).toBe("Left failed");
  expect(standing({ ...ISSUES[0], depends_on: [] }, "queued", byRef)).toBe("Queued: waiting for its turn");
  expect(standing({ ...ISSUES[0], pr_url: "https://github.com/o/r/pull/30" }, "review", byRef)).toBe("In review: pull request #30");
});

test("progress counts done issues and spend against the budget", () => {
  renderIn(<GoalProgress issues={ISSUES} spend={{ "t-3": 1.25, "t-5": 2.5 }} budget="10" />);
  expect(screen.getByText("1 of 8 issues done")).toBeTruthy();
  expect(screen.getByText(/\$3.75 spent of \$10.00 · about \$30.00 to finish/)).toBeTruthy();
});
