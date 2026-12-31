import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { MhEvent, PullChecks } from "../../api";
import { theme } from "../../theme";
import { About, EDGES, TaskPath } from "./TaskPath";
import { steps } from "./path";
import { BOX_BORDER_WIDTH, boxBackgrounds, boxBorderColors, contrast } from "../../components/boxBorder";

// A "#rrggbb" color as the browser reports a style that was set to it.
const rgb = (hex: string) => `rgb(${[1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16)).join(", ")})`;

let n = 0;
const ev = (event_type: string, minute: number, payload: Record<string, unknown> = {}, run_id: string | null = null): MhEvent => ({
  position: ++n, event_id: String(n), event_type, time_utc: new Date(Date.parse("2026-11-11T18:00:00Z") + minute * 60_000).toISOString(),
  source: "", actor: null, run_id, task_id: "t", payload,
});

const EVENTS = [
  ev("task_created", 0, { status: "queued" }),
  ev("task_admitted", 1),
  ev("run_prompt", 1, { kind: "task", template: "repo-task-v1", prompt: "Do the work" }, "t:run-1"),
  ev("turn_started", 2, { turn: 1 }, "t:run-1"),
  ev("turn_finished", 3, { turn: 1, text: "I changed the file." }, "t:run-1"),
  ev("attempt_finished", 11, { attempt: 1, tier: "complex", candidate: "harness:pi-careful/claude:claude-opus-5-5", decision: "finished", spent_usd: "3.5" }, "t:run-1"),
  ev("pull_request_opened", 11, { pr_url: "https://github.com/o/r/pull/9", files: ["a"] }),
  ev("pull_request_checks", 15, { state: "passed", failed: [] }),
  ev("run_prompt", 15, { kind: "review" }, "t:run-2"),
  ev("attempt_finished", 16, { attempt: 2, tier: "review", candidate: "harness:pi-review/openai-responses:gpt-6-sol", decision: "finished", spent_usd: "0.2" }, "t:run-2"),
  ev("pull_request_reviewed", 16, { round: 1, verdict: "changes", findings: 2 }),
  ev("run_prompt", 16, { kind: "fix" }, "t:run-3"),
];

function show(more: Partial<Parameters<typeof TaskPath>[0]> = {}, scheme: "light" | "dark" = "light") {
  const props = { events: EVENTS, onOpenRun: vi.fn(), onOpenReviews: vi.fn(), onPickRun: vi.fn(), ...more };
  render(
    <MantineProvider theme={theme} forceColorScheme={scheme}>
      <TaskPath {...props} />
    </MantineProvider>,
  );
  return props;
}

test("the path is drawn in rows, with the return a review's findings caused and where the task is now", () => {
  show();
  expect(within(screen.getByTestId("path-row-0")).getByText("Review round 1")).toBeTruthy();
  const second = screen.getByTestId("path-row-1");
  expect(within(second).getByText("Fix run")).toBeTruthy();
  expect(screen.queryByText("Now")).toBeNull();
  expect(screen.getByTestId("path-back").textContent).toContain("2 findings to fix");
  expect(screen.getByTestId("path-totals").textContent).toMatch(/2 runs|3 runs/);
  const line = screen.getByTestId("path-totals").textContent ?? "";
  expect(line).toMatch(/: .* working, .* waiting|: .* working ·/);
  expect(screen.getByText(/10 min · \$3\.50/)).toBeTruthy();
});

test("the drop line and the return connector's right border cover the same pixels", () => {
  show();
  const drop = screen.getByTestId("path-drop-0");
  const back = screen.getByTestId("path-back-right");
  const dropLeft = parseFloat(drop.style.left);
  expect(Number.isInteger(dropLeft)).toBe(true);
  expect(dropLeft).toBe(parseFloat(back.style.left) + parseFloat(back.style.width) - 3);
});

test("a run's box opens its terminal at once", () => {
  const props = show();
  fireEvent.click(screen.getByTestId("step-t:run-1"));
  expect(props.onOpenRun).toHaveBeenCalledWith("t:run-1");
  expect(screen.queryByTestId("picked")).toBeNull();
});

test("a review's box opens its round, checks open the Checks tab, and a pull request opens its changes", () => {
  const onOpenTab = vi.fn();
  const props = show({ onOpenTab });
  fireEvent.click(screen.getByTestId("step-t:run-2"));
  expect(props.onOpenReviews).toHaveBeenCalledWith(1);
  fireEvent.click(screen.getAllByText("Checks passed")[0]);
  expect(onOpenTab).toHaveBeenLastCalledWith("checks");
  fireEvent.click(screen.getByText("Pull request #9 opened"));
  expect(onOpenTab).toHaveBeenLastCalledWith("changes");
  expect(screen.queryByTestId("picked")).toBeNull();
});

test("a wait's box, which has nowhere else to go, opens below the path", () => {
  show();
  const wait = screen.getAllByRole("button").find((b) => b.getAttribute("data-testid")?.startsWith("step-") && /Queued|Waiting/.test(b.textContent ?? ""));
  fireEvent.click(wait!);
  expect(screen.getByTestId("picked")).toBeTruthy();
});

test("a link that names a run opens on that run's step, and no events is said plainly", () => {
  show({ pick: "t:run-1" });
  expect(within(screen.getByTestId("picked")).getByText("I changed the file.")).toBeTruthy();
  show({ events: [] });
  expect(screen.getByText(/Nothing yet: the task hasn't started/)).toBeTruthy();
});

test("the path's cost is the task's spend total when the page gives it one", () => {
  show({ usd: 12.34 });
  expect(screen.getByTestId("path-totals").textContent).toContain("$12.34");
});

afterEach(() => vi.useRealTimers());
// These tests are of the Diagram view; the Steps list has its own (StepList.test.tsx).
beforeEach(() => localStorage.setItem("mh:task-steps-view", "diagram"));

// In its first minute a task has no standing: the Task Manager has not looked at it yet.
test("a running task with no standing yet is still going: its time runs to now, in blue, and its newest step is now", () => {
  show({ standing: null, ended: false });
  expect(screen.getByTestId("path-totals").textContent).toContain("from start to now");
  expect(screen.getByTestId("path-elapsed").getAttribute("style")).toContain("blue");
  expect(screen.getByTestId("path-summary").textContent).toBe("Now: Fix run");
});

test("a closed task with no standing has ended: its time runs to the end", () => {
  show({ standing: null, ended: true });
  expect(screen.getByTestId("path-totals").textContent).toContain("from start to end");
  expect(screen.getByTestId("path-elapsed").getAttribute("style")).not.toContain("blue");
  expect(screen.getByTestId("path-summary").textContent).not.toMatch(/^Now/);
});

test("a step that is still going counts its time by the second", () => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-11-11T18:16:05Z"));
  show();
  const going = () => screen.getAllByText(/so far$/).map((e) => e.textContent);
  expect(going()).toContain("5 s so far");

  act(() => void vi.advanceTimersByTime(3000));
  expect(going()).toContain("8 s so far");
  act(() => void vi.advanceTimersByTime(60_000));
  expect(going()).toContain("1 min 8 s so far");
});


test("hovering a step shows what its box leaves out", async () => {
  show();
  fireEvent.mouseEnter(screen.getByTestId("step-t:run-2"));
  expect(await screen.findByText("Click to open round 1 in Reviews.")).toBeTruthy();
});

test("a box's hover adds what the box does not show: a review's summary and findings, a run's plan, never its run id", () => {
  const events = [
    ...EVENTS.slice(0, 3),
    ev("plan_updated", 4, { steps: [{ step: "List the refs", status: "done" }, { step: "Wire the picker", status: "in_progress" }] }, "t:run-1"),
    ...EVENTS.slice(3, 9),
    ev("review_submitted", 16, { summary: "The picker works, but a typed name is accepted unchecked.", findings: [{ path: "console/src/x.tsx", line: 42, body: "Refuse a name the list lacks." }, { path: "console/src/y.tsx", line: 7, body: "`pick` drops the last name.", problem: "The last name is missing." }] }, "t:run-2"),
    ...EVENTS.slice(9),
  ];
  const path = steps(events);
  const text = (key: string) => {
    const { container, unmount } = render(<MantineProvider theme={theme}><About step={path.find((s) => s.key === key)!} /></MantineProvider>);
    const found = container.textContent ?? "";
    unmount();
    return found;
  };
  const review = text("t:run-2");
  expect(review).toContain("The picker works, but a typed name is accepted unchecked.");
  expect(review).toContain("console/src/x.tsx:42: Refuse a name the list lacks.");
  expect(review).toContain("console/src/y.tsx:7: The last name is missing.");
  expect(review).toContain("Click to open round 1 in Reviews.");
  expect(review).not.toContain("t:run-2");
  expect(review).not.toContain("harness:pi-review");
  const run = text("t:run-1");
  expect(run).toContain("Its plan, 1 of 2 done:");
  expect(run).toContain("✓ List the refs");
  expect(run).not.toContain("$3.50");
});

test("a title with a word longer than its box, such as an email address, breaks inside the box", () => {
  show({ events: [...EVENTS, ev("task_retried", 20, { max_usd: "20.00" }), { ...ev("task_status_changed", 20, { from: "failed", to: "queued", reason: "a.very.long.name@a-long-company-name.example retried it" }), actor: "a.very.long.name@a-long-company-name.example" }] });

  for (const title of screen.getAllByTestId("step-title")) {
    expect(title.style.overflowWrap).toBe("anywhere");
    expect(title.style.minWidth).toBe("0");
  }
});

test("a box's icon shows its kind and the box still carries how the step went", () => {
  show({ planner: true });
  const box = screen.getByTestId("step-t:run-1");
  expect(within(box).getByTestId("step-icon").getAttribute("data-kind")).toBe("planner");
  expect(box.querySelector("[data-tone]")?.getAttribute("data-tone")).toBe("ok");
});

test("a box's left edge shows its tone color, not the line color", () => {
  show({ planner: true });
  const paper = screen.getByTestId("step-t:run-1").querySelector("[data-tone]") as HTMLElement;
  expect(paper.style.borderLeftColor).toBe(rgb(boxBorderColors.light.teal));
  expect(paper.style.borderLeftWidth).toBe("6px");
});

// The events above, with a wait for a person (a warning) and a failed run, so each tone has a box.
const EVERY_TONE = [
  ...EVENTS,
  ev("attempt_finished", 30, { attempt: 3, tier: "complex", decision: "failed", spent_usd: "1" }, "t:run-3"),
  ev("task_status_changed", 31, { from: "running", to: "blocked", reason: "it needs a person" }),
];

for (const scheme of ["light", "dark"] as const) {
  test(`${scheme}: each box has the shared border, its edge keeps its tone, and each border meets 3:1`, () => {
    show({ events: EVERY_TONE }, scheme);
    const colors = boxBorderColors[scheme];
    const papers = Array.from(document.querySelectorAll("[data-tone]")) as HTMLElement[];
    expect(new Set(papers.map((p) => p.dataset.tone))).toEqual(new Set(["ok", "bad", "warn", "plain"]));
    for (const paper of papers) {
      for (const side of ["Top", "Right", "Bottom"] as const) {
        expect(paper.style[`border${side}Width`]).toBe(`${BOX_BORDER_WIDTH}px`);
        expect(paper.style[`border${side}Color`]).toBe(rgb(colors.neutral));
      }
      expect(paper.style.borderLeftColor).toBe(rgb(colors[EDGES[paper.dataset.tone as keyof typeof EDGES]]));
      expect(parseFloat(paper.style.borderLeftWidth)).toBeGreaterThanOrEqual(BOX_BORDER_WIDTH);
      for (const color of [paper.style.borderTopColor, paper.style.borderLeftColor]) {
        for (const bg of boxBackgrounds[scheme]) expect(contrast(color, bg)).toBeGreaterThanOrEqual(3);
      }
    }
  });
}

test("a wait's box keeps its dashed border, and a box picked or under the pointer has the strong border", () => {
  show();
  const wait = screen.getAllByRole("button").find((b) => b.getAttribute("data-testid")?.startsWith("step-") && /Queued|Waiting/.test(b.textContent ?? ""))!;
  const paper = wait.querySelector("[data-tone]") as HTMLElement;
  expect(paper.style.borderTopStyle).toBe("dashed");
  expect(paper.style.borderLeftStyle).toBe("solid");
  const run = screen.getByTestId("step-t:run-1").querySelector("[data-tone]") as HTMLElement;
  expect(run.style.borderTopStyle).toBe("solid");

  const strong = rgb(boxBorderColors.light.strong);
  fireEvent.mouseEnter(screen.getByTestId("step-t:run-1"));
  expect(run.style.borderTopColor).toBe(strong);
  fireEvent.mouseLeave(screen.getByTestId("step-t:run-1"));
  expect(run.style.borderTopColor).toBe(rgb(boxBorderColors.light.neutral));
  fireEvent.click(wait);
  fireEvent.mouseLeave(wait);
  expect(paper.style.borderTopColor).toBe(strong);
  // Only the color changes: the box keeps its size.
  expect(paper.style.borderTopWidth).toBe(`${BOX_BORDER_WIDTH}px`);
});

test("a left edge keeps its tone color after one box is picked and then another", () => {
  show({ planner: true });
  const papers = () => Array.from(document.querySelectorAll("[data-tone]")) as HTMLElement[];
  const before = papers().map((p) => p.style.borderLeftColor);
  expect(before.length).toBeGreaterThan(1);
  fireEvent.click(papers()[0]);
  fireEvent.click(papers()[1]);
  expect(papers().map((p) => p.style.borderLeftColor)).toEqual(before);
  expect(before.some((c) => c.includes("gray-5"))).toBe(false);
  expect(papers().map((p) => p.style.borderTopWidth)).toEqual(papers().map(() => `${BOX_BORDER_WIDTH}px`));
});

test("a failed checks box opens the Checks tab on the commit its event names", () => {
  const onOpenTab = vi.fn();
  show({
    onOpenTab,
    events: [
      ev("task_created", 0, { status: "queued" }),
      ev("pull_request_opened", 1, { pr_url: "https://github.com/o/r/pull/9", files: ["a"] }),
      ev("pull_request_checks", 2, { state: "failed", failed: ["tests"], head_sha: "41f6d3f2aaaa" }),
      ev("pull_request_checks", 5, { state: "passed", failed: [], head_sha: "8cc573e5bbbb" }),
    ],
  });
  fireEvent.click(screen.getByText("Checks failed"));
  expect(onOpenTab).toHaveBeenLastCalledWith("checks", "41f6d3f2aaaa");
  fireEvent.click(screen.getByText("Checks passed"));
  expect(onOpenTab).toHaveBeenLastCalledWith("checks", "8cc573e5bbbb");
});

test("the open checks step draws each workflow inside its card, and that stage is wider than the others", () => {
  const checks: PullChecks = {
    repo: "o/r", number: 12, sha: "abc", of: "pull_request", state: "pending", passed: 1, failed: [], total: 2, usual_seconds: 10,
    checks: [
      { name: "tests", status: "completed", ended: "passed", started_at: "2026-11-11T18:00:00Z", completed_at: "2026-11-11T18:01:00Z", seconds: 8, usual_seconds: 8, url: "https://github.com/o/r/runs/tests" },
      { name: "browser", status: "in_progress", ended: null, started_at: "2026-11-11T18:01:00Z", completed_at: null, seconds: null, usual_seconds: 20, url: "https://github.com/o/r/runs/browser" },
    ],
    flows: [{ name: "control plane", path: "ci.yml", jobs: [{ id: "tests", needs: [], checks: ["tests"] }, { id: "browser", needs: ["tests"], checks: ["browser"] }] }],
  };
  const onShowRow = vi.fn();
  show({
    onShowRow,
    checks,
    events: [
      ev("task_created", 0, { status: "queued" }),
      ev("task_admitted", 1),
      ev("run_prompt", 1, { kind: "task" }, "t:wait"),
      ev("attempt_finished", 4, { attempt: 1, decision: "finished", spent_usd: "1" }, "t:wait"),
      ev("pull_request_opened", 4, { pr_url: "https://github.com/o/r/pull/12", files: ["a"] }),
    ],
  });
  expect(screen.getByText("Waiting for the pull request's checks")).toBeTruthy();
  expect(screen.getByTestId("checks-together").textContent).toContain("The review starts when every one has passed.");
  expect(screen.getByTestId("flow-open-ci.yml").textContent).toContain("control plane");
  expect(screen.getByTestId("flow-browser").querySelector(".mh-spin")).toBeTruthy();
  expect(screen.getByTestId("flow-tests").textContent).not.toContain("Passed");
  const columns = screen.getByTestId("path-columns").style.gridTemplateColumns.split(" ");
  expect(Number.parseInt(columns[2], 10)).toBeGreaterThan(184);
  expect(Number.parseInt(columns[0], 10)).toBe(184);
  expect(Number.parseInt(columns[3], 10)).toBe(184);
  fireEvent.click(screen.getByTestId("flow-tests"));
  expect(onShowRow).not.toHaveBeenCalled();
});
