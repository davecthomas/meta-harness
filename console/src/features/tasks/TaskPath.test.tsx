import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { MhEvent, PullCheck, PullChecks } from "../../api";
import { changed } from "../../data";
import { fakeTime, pass } from "../../testClock";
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
  const props = { taskId: "t", events: EVENTS, onOpenRun: vi.fn(), onOpenReviews: vi.fn(), onPickRun: vi.fn(), ...more };
  const drawn = (next: typeof more = {}) => (
    <MantineProvider theme={theme} forceColorScheme={scheme}>
      <TaskPath {...props} {...next} />
    </MantineProvider>
  );
  const page = render(drawn());
  // again: the same page, given something new.
  return { ...props, again: (next: typeof more) => page.rerender(drawn(next)) };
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
  // Each run's box names its model alone: no box holds the profile it ran on or the engine that called it.
  expect(within(screen.getByTestId("path-row-0")).getByText("claude-opus-5-5")).toBeTruthy();
  expect(within(screen.getByTestId("path-row-0")).getByText("gpt-6-sol")).toBeTruthy();
  expect(document.body.innerHTML).not.toMatch(/pi-(careful|review)|openai-responses/);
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

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});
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
  expect(review).not.toContain("pi-review");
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
  serve({});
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

// How the commits of a task's checks stand, as GET /v1/pulls/{task_id}/checks?sha= serves each. Any other is refused.
// It gives back every address asked for.
function serve(commits: Record<string, PullChecks>): string[] {
  const asked: string[] = [];
  vi.stubGlobal("fetch", async (url: string) => {
    asked.push(url);
    const found = commits[new URL(url, "http://muxxy").searchParams.get("sha") ?? ""];
    return new Response(JSON.stringify(found ?? { detail: "not a commit this task's checks ran on" }), { status: found ? 200 : 400 });
  });
  return asked;
}

const job = (name: string, more: Partial<PullCheck> = {}): PullCheck => ({
  name, status: "completed", ended: "passed", started_at: "2026-11-11T18:00:00Z", completed_at: "2026-11-11T18:01:00Z", seconds: 60, usual_seconds: 60, url: `https://github.com/o/r/runs/${name}`, ...more,
});
// A commit with two workflows: "control plane", whose browser job waits for its tests, and "lint", with one job.
const commit = (sha: string, more: { tests?: Partial<PullCheck>; browser?: Partial<PullCheck> } = {}): PullChecks => ({
  repo: "o/r", number: 9, sha, of: "pull_request", state: "passed", passed: 3, failed: [], total: 3, usual_seconds: 60,
  checks: [job("tests", more.tests), job("browser", more.browser), job("lint")],
  flows: [
    { name: "control plane", path: "ci.yml", jobs: [{ id: "tests", needs: [], checks: ["tests"] }, { id: "browser", needs: ["tests"], checks: ["browser"] }] },
    { name: "lint", path: "lint.yml", jobs: [{ id: "lint", needs: [], checks: ["lint"] }] },
  ],
});
const FAILED = { ...commit("c1", { browser: { ended: "failed" } }), state: "failed" as const, passed: 2, failed: ["browser"] };
const MERGE = { ...commit("m1"), of: "merge" as const };
// A finished task: its first commit's checks failed, a fix run's commit passed, and so did the merge commit.
const FINISHED = () => [
  ev("task_created", 0, { status: "queued" }),
  ev("pull_request_opened", 1, { pr_url: "https://github.com/o/r/pull/9", files: ["a"] }),
  ev("pull_request_checks", 4, { state: "failed", failed: ["browser"], head_sha: "c1" }),
  ev("run_prompt", 4, { kind: "fix" }, "t:run-2"),
  ev("attempt_finished", 6, { attempt: 2, tier: "fix", decision: "finished", spent_usd: "0.2" }, "t:run-2"),
  ev("pull_request_checks", 9, { state: "passed", failed: [], head_sha: "c2" }),
  ev("pull_request_merged", 10, { pr_url: "https://github.com/o/r/pull/9", merge_sha: "m1" }),
  ev("merge_checks", 15, { state: "passed", failed: [], merge_sha: "m1" }),
  ev("task_status_changed", 15, { from: "running", to: "closed", reason: "merged" }),
];
// The card of the step with this title.
const cardOf = (title: string) => screen.getByText(title).closest<HTMLElement>("[data-testid^='step-p'], [data-testid^='step-after-']")!;
// The arrow that opens and closes a checks step's card, and the one of a workflow's box.
const cardArrow = (title: string) => within(cardOf(title)).getByRole("button", { name: "Workflows" });
const boxArrow = (box: HTMLElement) => box.querySelector<HTMLElement>("button[aria-expanded]")!;
const expanded = (arrow: HTMLElement) => arrow.getAttribute("aria-expanded");
// Opens a checks step's card and gives the picture in it, once its commit is read.
async function openCard(title: string): Promise<HTMLElement> {
  fireEvent.click(cardArrow(title));
  return within(cardOf(title)).findByTestId("check-flows");
}
const stages = () => screen.getByTestId("path-columns").style.gridTemplateColumns.split(" ").map((w) => Number.parseInt(w, 10));
// A stage one job wide, and one two jobs wide.
const [CARD, ONE, TWO] = [184, 330, 594];

const RUNNING = { status: "in_progress", ended: null, completed_at: null, seconds: null } as const;
// Two rounds of checks on a pull request, then its checks on the newest commit, which the task waits for.
const WAITING = () => [
  ev("pull_request_opened", 1, { pr_url: "https://github.com/o/r/pull/9", files: ["a"] }),
  ev("pull_request_checks", 4, { state: "failed", failed: ["browser"], head_sha: "c1" }),
  ev("run_prompt", 4, { kind: "fix" }, "t:run-2"),
  ev("attempt_finished", 6, { attempt: 2, tier: "fix", decision: "finished", spent_usd: "0.2" }, "t:run-2"),
];
const WAITS = "Waiting for the pull request's checks";

test("a finished task's checks steps start closed: each shows its own words at one stage's width, and no commit is read", async () => {
  const asked = serve({ c1: FAILED, c2: commit("c2"), m1: MERGE });
  show({ events: FINISHED(), ended: true });
  await act(async () => undefined);
  expect(asked).toEqual([]);
  expect(screen.queryByTestId("check-flows")).toBeNull();
  expect(screen.queryByTestId("checks-together")).toBeNull();
  for (const title of ["Checks failed", "Checks passed", "Merge commit's checks passed"]) expect(expanded(cardArrow(title))).toBe("false");
  expect(stages()).toEqual([CARD, CARD, CARD, CARD, CARD]);

  const failed = cardOf("Checks failed");
  expect(failed.style.borderLeftColor).toBe(rgb(boxBorderColors.light.red));
  expect(failed.textContent).toContain("3 min");
  expect(failed.textContent).not.toContain("so far");
  expect(within(failed).queryByTestId("step-checks")).toBeNull();
  expect(within(failed).getByTestId("step-icon").getAttribute("data-kind")).toBe("checks");
  expect(cardOf("Checks passed").style.borderLeftColor).toBe(rgb(boxBorderColors.light.teal));
  expect(within(cardOf("Merge commit's checks passed")).getByTestId("step-icon").getAttribute("data-kind")).toBe("merge_checks");
});

test("opening a checks step reads its commit once and shows each workflow closed with its count, whatever its state, and the same arrow closes the step", async () => {
  const mixed = { ...commit("c1", { browser: { ended: "failed" } }), state: "failed" as const, checks: [job("tests"), job("browser", { ended: "failed" }), job("lint", RUNNING)] };
  const asked = serve({ c1: mixed, c2: commit("c2"), m1: MERGE });
  show({ events: FINISHED(), ended: true });
  const picture = await openCard("Checks failed");
  expect(asked).toEqual(["/v1/pulls/t/checks?sha=c1"]);
  expect(expanded(cardArrow("Checks failed"))).toBe("true");
  expect(within(picture).getByTestId("checks-together").textContent).toBe("These ran at the same time. None waited on another.");

  // A closed box says how its checks stand: its edge, its mark and its count.
  const failed = within(picture).getByTestId("flow-closed-ci.yml");
  expect(failed.textContent).toBe("control plane1 failed, 1 passed");
  expect(failed.style.borderLeftColor).toBe(rgb(boxBorderColors.light.red));
  const running = within(picture).getByTestId("flow-closed-lint.yml");
  expect(running.textContent).toBe("lint1 running");
  expect(running.style.borderLeftColor).toBe(rgb(boxBorderColors.light.blue));
  expect(running.querySelector(".mh-spin")).toBeTruthy();
  for (const box of [failed, running]) expect(expanded(boxArrow(box))).toBe("false");
  expect(within(picture).queryByRole("group", { name: /jobs in the order they run/ })).toBeNull();
  expect(stages()).toEqual([CARD, CARD, ONE, CARD, CARD]);

  fireEvent.click(cardArrow("Checks failed"));
  expect(expanded(cardArrow("Checks failed"))).toBe("false");
  expect(screen.queryByTestId("check-flows")).toBeNull();
  expect(stages()).toEqual([CARD, CARD, CARD, CARD, CARD]);
});

test("each checks step draws its own commit's workflows, the merge commit's too, and one opened again shows them at once", async () => {
  const asked = serve({ c1: FAILED, c2: commit("c2"), m1: MERGE });
  show({ events: FINISHED(), ended: true });
  for (const title of ["Checks failed", "Checks passed", "Merge commit's checks passed"]) await openCard(title);
  expect(asked).toEqual(["/v1/pulls/t/checks?sha=c1", "/v1/pulls/t/checks?sha=c2", "/v1/pulls/t/checks?sha=m1"]);
  const counts = (title: string) => within(cardOf(title)).getByTestId("flow-closed-ci.yml").textContent;
  expect(counts("Checks failed")).toContain("1 failed, 1 passed");
  expect(counts("Checks passed")).toContain("2 passed");
  expect(counts("Merge commit's checks passed")).toContain("2 passed");

  fireEvent.click(cardArrow("Checks passed"));
  expect(screen.getAllByTestId("check-flows")).toHaveLength(2);
  fireEvent.click(cardArrow("Checks passed"));
  expect(counts("Checks passed")).toContain("2 passed");
});

test("a workflow's arrow draws its jobs and widens the stage, and the same arrow closes it and narrows the stage", async () => {
  serve({ c1: FAILED, c2: commit("c2"), m1: MERGE });
  show({ events: FINISHED(), ended: true });
  const picture = await openCard("Checks failed");
  const arrow = boxArrow(within(picture).getByTestId("flow-closed-ci.yml"));
  fireEvent.click(arrow);
  const open = within(picture).getByTestId("flow-open-ci.yml");
  expect(expanded(boxArrow(open))).toBe("true");
  expect(within(open).getByTestId("flow-browser")).toBeTruthy();
  expect(open.textContent).not.toContain("1 failed, 1 passed");
  expect(within(picture).getByTestId("flow-closed-lint.yml")).toBeTruthy();
  expect(stages()).toEqual([CARD, CARD, TWO, CARD, CARD]);

  fireEvent.click(boxArrow(open));
  expect(expanded(boxArrow(within(picture).getByTestId("flow-closed-ci.yml")))).toBe("false");
  expect(within(picture).queryByTestId("flow-browser")).toBeNull();
  expect(stages()).toEqual([CARD, CARD, ONE, CARD, CARD]);
});

test("Other checks starts closed with its count, and its arrow opens and closes it", async () => {
  const more = commit("c2");
  serve({ c2: { ...more, checks: [...more.checks, job("license", { ended: "failed" }), job("preview")] } });
  show({ events: FINISHED(), ended: true });
  const other = within(await openCard("Checks passed")).getByTestId("flow-other");
  expect(other.textContent).toBe("Other checks1 failed, 1 passed");
  expect(other.style.borderLeftColor).toBe(rgb(boxBorderColors.light.red));
  expect(expanded(boxArrow(other))).toBe("false");

  fireEvent.click(boxArrow(other));
  expect(expanded(boxArrow(other))).toBe("true");
  expect(within(other).getByTestId("flow-license")).toBeTruthy();
  expect(within(other).getByTestId("flow-preview")).toBeTruthy();
  expect(screen.getByTestId("flow-closed-ci.yml")).toBeTruthy();

  fireEvent.click(boxArrow(other));
  expect(expanded(boxArrow(other))).toBe("false");
  expect(within(other).queryByTestId("flow-license")).toBeNull();
});

test("on a narrow screen the card and its workflows open and close the same way, with the jobs down the page", async () => {
  vi.stubGlobal("matchMedia", (query: string) => ({ matches: query.includes("max-width"), media: query, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} }));
  const asked = serve({ c1: FAILED, c2: commit("c2"), m1: MERGE });
  show({ events: FINISHED(), ended: true });
  expect(screen.getByTestId("path-stacked")).toBeTruthy();
  expect(screen.queryByTestId("check-flows")).toBeNull();
  const picture = await openCard("Checks failed");
  expect(asked).toEqual(["/v1/pulls/t/checks?sha=c1"]);
  fireEvent.click(boxArrow(within(picture).getByTestId("flow-closed-ci.yml")));
  expect(within(picture).getByRole("group", { name: /jobs in the order they run/ }).getAttribute("data-stacked")).toBe("true");
  fireEvent.click(boxArrow(within(picture).getByTestId("flow-open-ci.yml")));
  expect(within(picture).queryByRole("group", { name: /jobs in the order they run/ })).toBeNull();
  fireEvent.click(cardArrow("Checks failed"));
  expect(screen.queryByTestId("check-flows")).toBeNull();
});

test("an ended checks step's title says when it ran and opens the Checks tab on its commit, and a job with no log asks for its row there", async () => {
  const onOpenTab = vi.fn();
  const onShowRow = vi.fn();
  serve({ c1: { ...FAILED, checks: FAILED.checks.map((c) => (c.name === "tests" ? { ...c, url: null } : c)) }, c2: commit("c2"), m1: MERGE });
  show({ events: FINISHED(), ended: true, onOpenTab, onShowRow });
  const title = within(cardOf("Checks failed")).getByRole("button", { name: "Checks failed" });
  fireEvent.click(title);
  expect(onOpenTab).toHaveBeenLastCalledWith("checks", "c1");
  // The title is no arrow: the card stays closed.
  expect(expanded(cardArrow("Checks failed"))).toBe("false");
  fireEvent.click(screen.getByText("Merge commit's checks passed"));
  expect(onOpenTab).toHaveBeenLastCalledWith("checks", "m1");

  const picture = await openCard("Checks failed");
  fireEvent.click(boxArrow(within(picture).getByTestId("flow-closed-ci.yml")));
  fireEvent.click(within(picture).getByTestId("flow-tests"));
  expect(onShowRow).toHaveBeenLastCalledWith("tests", "c1");
  expect(within(picture).getByTestId("flow-open-ci.yml")).toBeTruthy();
  expect(onOpenTab).toHaveBeenCalledTimes(2);
  fireEvent.mouseEnter(title);
  expect((await screen.findByRole("tooltip")).textContent).toMatch(/2026.* to /);
});

test("an opened checks step says its commit is being read, as wide as it will be once the read answers", async () => {
  let answer!: (response: Response) => void;
  vi.stubGlobal("fetch", () => new Promise<Response>((done) => (answer = done)));
  show({ events: FINISHED(), ended: true });
  fireEvent.click(cardArrow("Checks failed"));
  await act(async () => undefined);
  expect(within(cardOf("Checks failed")).getByText("Reading the checks…")).toBeTruthy();
  expect(stages()).toEqual([CARD, CARD, ONE, CARD, CARD]);
  await act(async () => answer(new Response(JSON.stringify(FAILED), { status: 200 })));
  expect(await within(cardOf("Checks failed")).findByTestId("check-flows")).toBeTruthy();
  expect(screen.queryByText("Reading the checks…")).toBeNull();
  expect(stages()).toEqual([CARD, CARD, ONE, CARD, CARD]);
});

for (const view of ["diagram", "list"] as const) {
  // Opens the step that says its checks failed, and gives the part of the page that shows what is in it.
  const openStep = (): HTMLElement => {
    if (view === "diagram") {
      fireEvent.click(cardArrow("Checks failed"));
      return cardOf("Checks failed");
    }
    fireEvent.click(screen.getByText(/^Checks failed/));
    return screen.getByTestId("list-opened");
  };

  test(`${view}: a commit that cannot be read says so in its opened step`, async () => {
    localStorage.setItem("mh:task-steps-view", view);
    serve({});
    show({ events: FINISHED(), ended: true });
    const said = await within(openStep()).findByTestId("read-failed");
    expect(said.textContent).toBe("Could not read this commit's checks: not a commit this task's checks ran on. The page tries again in 30 seconds.");
    expect(screen.queryByText("Reading the checks…")).toBeNull();
  });

  test(`${view}: a commit with no workflow says so in its opened step`, async () => {
    localStorage.setItem("mh:task-steps-view", view);
    serve({ c1: { ...FAILED, flows: [] } });
    show({ events: FINISHED(), ended: true });
    expect(await within(openStep()).findByText("No workflow to draw for this commit. The Checks tab lists its checks.")).toBeTruthy();
    expect(screen.queryByTestId("check-flows")).toBeNull();
  });
}

test("a later read of an opened step's commit that fails keeps its workflows on show and says so", async () => {
  const commits: Record<string, PullChecks> = { c1: FAILED };
  serve(commits);
  show({ events: FINISHED(), ended: true });
  const picture = await openCard("Checks failed");
  delete commits.c1;
  await act(() => changed({ kinds: ["task"], task: "t" }));
  expect(within(cardOf("Checks failed")).getByTestId("read-failed").textContent).toContain("The last result may be out of date.");
  expect(within(picture).getByTestId("flow-closed-ci.yml")).toBeTruthy();
});

test("while an outside system holds the task, an ended step's failed check raises no alarm", async () => {
  serve({ c1: FAILED, c2: commit("c2"), m1: MERGE });
  show({ events: FINISHED(), system: "actions" });
  expect(cardOf("Checks failed").style.borderLeftColor).toBe(rgb(boxBorderColors.light.neutral));
  const workflow = within(await openCard("Checks failed")).getByTestId("flow-closed-ci.yml");
  expect(workflow.style.borderLeftColor).not.toBe(rgb(boxBorderColors.light.red));
  expect(workflow.textContent).toContain("1 did not pass, 1 passed");
  fireEvent.click(boxArrow(workflow));
  expect(screen.getByTestId("flow-browser").textContent).toContain("Did not pass");
});

test("in a stage a picture widened, each card keeps its own width: a plain card one stage, a checks step its picture", async () => {
  serve({ c1: FAILED, c2: commit("c2"), m1: MERGE });
  show({ events: FINISHED() });
  fireEvent.click(boxArrow(within(await openCard("Checks failed")).getByTestId("flow-closed-ci.yml")));
  await openCard("Checks passed");
  // The failed step's open workflow makes the stage two jobs wide. Its neighbors are not stretched across it.
  expect(stages()[2]).toBe(TWO);
  const width = (title: string) => cardOf(title).parentElement!.style.width;
  expect(width("Checks failed")).toBe(`${TWO}px`);
  expect(width("Pull request #9 opened")).toBe(`${CARD}px`);
  expect(width("Checks passed")).toBe(`${ONE}px`);
});

test("a task a stopped check left waiting draws the stopped commit's workflows in its dashed card, and its title still opens the step below the path", async () => {
  const STOPPED = { ...commit("c1", { browser: { ended: "stopped", said: "Stopped at its 10-minute time limit." } }), state: "stopped" as const, passed: 2, stopped: ["browser"] };
  serve({ c1: STOPPED });
  const onOpenTab = vi.fn();
  show({
    onOpenTab,
    events: [
      ev("task_created", 0, { status: "queued" }),
      ev("pull_request_opened", 1, { pr_url: "https://github.com/o/r/pull/9", files: ["a"] }),
      ev("pull_request_checks", 12, { state: "stopped", failed: [], head_sha: "c1", stopped: [{ name: "browser" }] }),
      ev("task_status_changed", 12, { from: "running", to: "review_unresolved", reason: "browser stopped twice at its 10-minute time limit", summary: "A check stopped at its time limit" }),
    ],
  });
  const card = cardOf("A check stopped at its time limit");
  // The task waits here for its operator, so the box stays dashed, and its checks are over.
  expect(card.style.borderTopStyle).toBe("dashed");
  const workflow = within(await openCard("A check stopped at its time limit")).getByTestId("flow-closed-ci.yml");
  expect(workflow.textContent).toContain("1 stopped, 1 passed");
  expect(within(card).getByTestId("checks-together").textContent).toBe("These ran at the same time. None waited on another.");
  expect(within(card).queryByTestId("step-checks")).toBeNull();
  fireEvent.click(boxArrow(workflow));
  expect(within(card).getByTestId("flow-browser").textContent).toContain("Stopped at its 10-minute time limit.");
  // The plain card of this step opens below the path, and so does its title here.
  fireEvent.click(within(card).getByRole("button", { name: "A check stopped at its time limit" }));
  expect(onOpenTab).not.toHaveBeenCalled();
  expect(screen.getByTestId("picked").textContent).toContain("A check stopped at its time limit");
});

test("the step still waiting says how its checks stand while closed, and opens and closes with no read of its own", async () => {
  const asked = serve({});
  const onShowRow = vi.fn();
  const onOpenTab = vi.fn();
  show({ onShowRow, onOpenTab, checks: { ...commit("c2", { browser: RUNNING }), state: "pending", passed: 2 }, events: WAITING() });
  const card = cardOf(WAITS);
  expect(within(card).getByTestId("step-checks").textContent).toMatch(/^2 of 3 passed, browser running /);
  expect(card.style.borderLeftColor).toBe(rgb(boxBorderColors.light.blue));
  expect(expanded(cardArrow(WAITS))).toBe("false");
  expect(screen.queryByTestId("check-flows")).toBeNull();
  expect(stages()).toEqual([CARD, CARD, CARD, CARD, CARD]);

  fireEvent.click(cardArrow(WAITS));
  const picture = within(card).getByTestId("check-flows");
  expect(expanded(cardArrow(WAITS))).toBe("true");
  expect(within(card).getByTestId("step-checks")).toBeTruthy();
  expect(within(picture).getByTestId("checks-together").textContent).toContain("The review starts when every one has passed.");
  expect(stages()).toEqual([CARD, CARD, ONE, CARD, CARD]);
  const workflow = within(picture).getByTestId("flow-closed-ci.yml");
  expect(workflow.textContent).toBe("control plane1 running, 1 passed");
  fireEvent.click(boxArrow(workflow));
  expect(within(picture).getByTestId("flow-browser").querySelector(".mh-spin")).toBeTruthy();
  expect(within(picture).getByTestId("flow-tests").textContent).not.toContain("Passed");
  expect(stages()).toEqual([CARD, CARD, TWO, CARD, CARD]);
  // A job with a log opens its log, and the card's title opens the Checks tab on the commit the task waits on.
  fireEvent.click(within(picture).getByTestId("flow-tests"));
  expect(onShowRow).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText(WAITS));
  expect(onOpenTab).toHaveBeenLastCalledWith("checks");

  fireEvent.click(cardArrow(WAITS));
  expect(screen.queryByTestId("check-flows")).toBeNull();
  expect(stages()).toEqual([CARD, CARD, CARD, CARD, CARD]);
  await act(async () => undefined);
  expect(asked).toEqual([]);
});

test("while a commit's checks run again, the step that waits draws them and the earlier step on that commit stays plain", async () => {
  const asked = serve({ c1: FAILED, c2: commit("c2") });
  show({
    checks: { ...commit("c2", { browser: RUNNING }), state: "pending" },
    events: [
      ev("pull_request_opened", 1, { pr_url: "https://github.com/o/r/pull/9", files: ["a"] }),
      ev("pull_request_checks", 4, { state: "failed", failed: ["browser"], head_sha: "c1" }),
      ev("pull_request_checks", 8, { state: "stopped", failed: [], stopped: [{ name: "browser" }], head_sha: "c2" }),
      ev("remedy_applied", 8, { situation: "checks_stopped", remedy: "start_checks", because: "browser stopped", did: "Muxxy started it again", checks: ["browser"] }),
    ],
  });
  expect(screen.getAllByRole("button", { name: "Workflows" })).toHaveLength(2);
  expect(within(screen.getByText("Checks stopped").closest("button")!).queryByText("Workflows")).toBeNull();
  const failed = await openCard("Checks failed");
  expect(within(failed).getByTestId("checks-together").textContent).toContain("These ran");
  fireEvent.click(screen.getAllByRole("button", { name: "Workflows" })[1]);
  expect(screen.getAllByTestId("check-flows")).toHaveLength(2);
  expect(asked).toEqual(["/v1/pulls/t/checks?sha=c1"]);
});

test("as the checks a step waits for change, no workflow opens or closes by itself", () => {
  const lint = (more: Partial<PullCheck>) => ({ ...commit("c2"), state: "pending" as const, checks: [job("tests"), job("browser", RUNNING), job("lint", more)] });
  const page = show({ checks: lint(RUNNING), events: WAITING() });
  fireEvent.click(cardArrow(WAITS));
  fireEvent.click(boxArrow(screen.getByTestId("flow-closed-ci.yml")));
  // The opened workflow passes, and the closed one fails.
  page.again({ checks: { ...lint({ ended: "failed" }), checks: [job("tests"), job("browser"), job("lint", { ended: "failed" })] } });
  expect(screen.getByTestId("flow-open-ci.yml").style.borderLeftColor).toBe(rgb(boxBorderColors.light.teal));
  expect(screen.getByTestId("flow-closed-lint.yml").textContent).toBe("lint1 failed");
  expect(stages()).toEqual([CARD, CARD, TWO, CARD, CARD]);
});

test("a round of checks that ends while its card is open stays open as the step that ended, with the workflow a person opened", async () => {
  serve({ c1: FAILED, c2: commit("c2") });
  const page = show({ checks: { ...commit("c2", { browser: RUNNING }), state: "pending", passed: 2 }, events: WAITING() });
  fireEvent.click(cardArrow(WAITS));
  fireEvent.click(boxArrow(screen.getByTestId("flow-closed-ci.yml")));
  // The checks pass: the step that waited is gone, and the step that ended names the same commit.
  page.again({ checks: commit("c2"), events: [...WAITING(), ev("pull_request_checks", 9, { state: "passed", failed: [], head_sha: "c2" })] });
  expect(expanded(cardArrow("Checks passed"))).toBe("true");
  const picture = await within(cardOf("Checks passed")).findByTestId("check-flows");
  expect(within(picture).getByTestId("flow-open-ci.yml")).toBeTruthy();
  expect(within(picture).getByTestId("flow-closed-lint.yml")).toBeTruthy();
  expect(stages()).toEqual([CARD, CARD, TWO, CARD, CARD]);
  // The earlier round on another commit was never opened.
  expect(expanded(cardArrow("Checks failed"))).toBe("false");
});

for (const view of ["diagram", "list"] as const) {
  test(`${view}: a check still going on a finished task's commit counts its time by the second`, async () => {
    localStorage.setItem("mh:task-steps-view", view);
    fakeTime("2026-11-11T18:20:00Z");
    serve({ m1: { ...MERGE, state: "pending", checks: [job("tests"), job("lint"), job("browser", { status: "in_progress", ended: null, started_at: "2026-11-11T18:19:00Z", completed_at: null, seconds: null })] } });
    show({ events: FINISHED().slice(-3), ended: true });
    fireEvent.click(view === "list" ? screen.getByText(/Merge commit's checks passed/) : cardArrow("Merge commit's checks passed"));
    await pass(0);
    fireEvent.click(boxArrow(screen.getByTestId("flow-closed-ci.yml")));
    expect(screen.getByTestId("flow-browser").textContent).toContain("1 min so far");
    await pass(3000);
    expect(screen.getByTestId("flow-browser").textContent).toContain("1 min 3 s so far");
  });
}
