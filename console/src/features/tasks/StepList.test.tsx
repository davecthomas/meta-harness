import { fireEvent, render, screen, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { MhEvent, PullChecks, TaskStanding } from "../../api";
import { theme } from "../../theme";
import { TaskPath } from "./TaskPath";
import { steps } from "./path";
import { saysOnce } from "../../saysOnce";
import { summary } from "./StepList";

let n = 0;
let clock = Date.parse("2026-12-01T19:50:00Z");
const ev = (event_type: string, payload: Record<string, unknown> = {}, after = 0, more: Partial<MhEvent> = {}): MhEvent => {
  clock += after * 1000;
  return { position: ++n, event_id: String(n), event_type, time_utc: new Date(clock).toISOString(), source: "", actor: null, run_id: null, task_id: "t", payload, ...more };
};
const run = (id: number, kind: string, tier: string, seconds: number): MhEvent[] => [
  ev("run_prompt", { kind, run_id: `t:run-${id}` }, 0, { run_id: `t:run-${id}` }),
  ev("run_finished", { turns: 10, usage: { usd: 0.5 } }, seconds, { run_id: `t:run-${id}` }),
  ev("attempt_finished", { attempt: id, tier, candidate: "harness:pi/claude:claude-opus-5-5", decision: "finished", spent_usd: "0.5" }, 1, { run_id: `t:run-${id}` }),
];

// Like #873's task: its first try changed nothing and Muxxy ran it again; then a pull request, failed checks, a
// fix, and checks that it waits for now.
const RETRIED = (): MhEvent[] => [
  ev("task_created", { status: "queued" }), ev("task_admitted", {}, 3), ev("task_status_changed", { from: "queued", to: "running" }),
  ...run(1, "task", "complex", 60),
  ev("task_status_changed", { from: "running", to: "failed", reason: "run 1 finished, but pi changed nothing" }, 5),
  ev("task_retried", { action: "retry" }, 50, { actor: "supervisor" }),
  ev("task_status_changed", { from: "failed", to: "queued" }),
  ev("task_status_changed", { from: "queued", to: "running" }, 5),
  ...run(2, "task", "complex", 120),
  ev("pull_request_opened", { pr_url: "https://github.com/o/r/pull/873", files: ["a"] }, 5),
  ev("pull_request_checks", { state: "failed", failed: ["dependency audit"] }, 600),
  ...run(3, "fix", "fix", 90),
  ev("pull_request_checks", { state: "pending", failed: [] }, 1),
];

function show(events: MhEvent[], standing?: TaskStanding | null, ended?: boolean, checks?: PullChecks) {
  render(
    <MantineProvider theme={theme}>
      <TaskPath taskId="t" checks={checks} events={events} standing={standing} ended={ended} onOpenRun={() => undefined} onOpenReviews={() => undefined} />
    </MantineProvider>,
  );
}

beforeEach(() => localStorage.clear());
afterEach(() => vi.unstubAllGlobals());

// The standing sentence, drawn across the summary and the step list, passed to saysOnce: how many times it shows.
function standingOnce(): number {
  const both = document.createElement("div");
  for (const id of ["path-summary", "standing-step"]) {
    const part = screen.queryByTestId(id);
    if (part) both.append(part.cloneNode(true));
  }
  saysOnce(both, { facts: ["Running: The workflow"] });
  return (both.textContent ?? "").split("Running: The workflow").length - 1;
}

const STANDING = { owner: "workflow", situation: "running", reason: "", ask: null, since: "2026-12-01T19:50:00Z", checked_at: "2026-12-01T19:50:00Z", attempts: 0, last_error: null, step: { name: "Running", owner: "workflow" } } as TaskStanding;

test("the steps are one list by default: the earlier try is closed and named, and no step is marked Now", () => {
  const events = RETRIED();
  show(events, STANDING);
  const list = screen.getByTestId("step-list");
  expect(within(list).getByTestId("try-1").textContent).toBe("▸ Try 1: Run 1 finished, but pi changed nothing. Muxxy ran it again.");
  expect(within(list).queryByText(/Earlier try failed/)).toBeNull();
  expect(within(list).queryByText("Now")).toBeNull();
  // The step and its owner are the standing's, drawn under the steps.
  expect(within(list).getByTestId("standing-step").textContent).toBe("2.8. Running: The workflow");
  // The standing sentence is drawn once across the summary and the list.
  expect(screen.getByTestId("path-summary").textContent).toBe("");
  expect(standingOnce()).toBe(1);
  // A step that came again says why, never only that it came back.
  for (const again of within(list).queryAllByTestId("step-again")) expect(again.textContent).not.toMatch(/^(back again|Queued again)$/i);

  // Opened, the try shows its steps, its run among them.
  const before = within(list).getAllByRole("button").length;
  fireEvent.click(within(list).getByTestId("try-1"));
  expect(within(list).getByTestId("try-1").getAttribute("aria-expanded")).toBe("true");
  expect(within(list).getAllByRole("button").length).toBeGreaterThan(before);
});

test("the diagram has no standing line under it, so the summary draws it once", () => {
  localStorage.setItem("mh:task-steps-view", "diagram");
  show(RETRIED(), STANDING);
  expect(screen.getByTestId("path-summary").textContent).toBe("Running: The workflow");
  expect(standingOnce()).toBe(1);
});

test("a step opens to show its times and words, and the chosen view is kept", () => {
  const events = RETRIED();
  show(events);
  const last = steps(events).at(-1)!;
  fireEvent.click(screen.getByTestId(`list-step-${last.key}`));
  expect(screen.getByTestId("list-opened")).toBeTruthy();

  fireEvent.click(screen.getByText("Diagram"));
  expect(localStorage.getItem("mh:task-steps-view")).toBe("diagram");
  expect(screen.getByTestId("path-row-0")).toBeTruthy();
});

// In its first minute a task has no standing: the Task Manager has not looked at it yet.
test("a running task with no standing yet shows its newest step as its current step, under its steps", () => {
  const events = RETRIED();
  show(events, null, false);
  const list = screen.getByTestId("step-list");
  const line = within(list).getByTestId("standing-step").textContent ?? "";
  expect(line).toMatch(/^2\.\d+\. /);
  expect(line.replace(/^2\.\d+\. /, "")).toBe(`Now: ${steps(events).at(-1)!.title}`);
  // Drawn once: the summary above the list is left empty.
  expect(screen.getByTestId("path-summary").textContent).toBe("");
});

test("a closed task with no standing shows no current step, and says its outcome in the past tense", () => {
  show([...RETRIED(), ev("task_status_changed", { from: "running", to: "closed", reason: "merged" }, 5)], null, true);
  expect(within(screen.getByTestId("step-list")).queryByTestId("standing-step")).toBeNull();
  expect(screen.getByTestId("path-summary").textContent).toBe("Closed: merged.");
});

test("the summary is the standing's step, and an ended task says its outcome in the past tense", () => {
  const ended = [...RETRIED(), ev("task_status_changed", { from: "running", to: "closed", reason: "merged" }, 5)];
  const path = steps(ended);
  expect(summary(path)).toBe("Closed: merged.");
  expect(summary(path, { ...STANDING, over: true })).toBe("Closed: merged.");
  expect(summary([])).toBe("Nothing has happened yet.");
  expect(summary(steps(RETRIED()), STANDING)).toBe("Running: The workflow");
  // With no standing, a task the Task API says has not ended is at its newest step now.
  const going = steps(RETRIED());
  expect(summary(going, null, false)).toBe(`Now: ${going.at(-1)!.title}`);
  expect(summary(path, null, true)).toBe("Closed: merged.");
  expect(summary(path, { ...STANDING, over: true }, false)).toBe("Closed: merged.");
});

const numbersIn = (list: HTMLElement): string[] => within(list).getAllByTestId("step-number").map((e) => (e.textContent ?? "").trim());

test("a task with one try numbers its steps 1, 2, 3 and the waiting step takes the next number", () => {
  const events = RETRIED().filter((e) => e.run_id !== "t:run-1").slice(0, 0);
  const one = [ev("task_created", { status: "queued" }), ev("task_admitted", {}, 3), ev("task_status_changed", { from: "queued", to: "running" }), ...run(1, "task", "complex", 60)];
  void events;
  show(one, STANDING);
  const list = screen.getByTestId("step-list");
  const got = numbersIn(list);
  expect(got.slice(0, 3)).toEqual(["1.", "2.", "3."]);
  expect(got.at(-1)).toBe(`${got.length}.`);
  expect(list.tagName).toBe("OL");
});

test("with two tries, the second try's steps are 2.1, 2.2 and the first try's are 1.1, 1.2 once opened", () => {
  show(RETRIED(), STANDING);
  const list = screen.getByTestId("step-list");
  const second = numbersIn(list);
  expect(second.slice(0, 2)).toEqual(["2.1.", "2.2."]);
  fireEvent.click(within(list).getByTestId("try-1"));
  expect(numbersIn(list).slice(0, 2)).toEqual(["1.1.", "1.2."]);
  expect(numbersIn(list).at(-1)).toMatch(/^2\.\d+\.$/);
});

// How a commit's checks stand: one workflow, whose one job passed unless it says otherwise.
const commit = (sha: string, more: Partial<PullChecks["checks"][number]> = {}): PullChecks => ({
  repo: "o/r", number: 873, sha, of: "pull_request", state: more.status ? "pending" : more.ended === "failed" ? "failed" : "passed", passed: 0, failed: [], total: 1, usual_seconds: null,
  checks: [{ name: "audit", status: "completed", ended: "passed", started_at: "2026-12-01T19:50:00Z", completed_at: "2026-12-01T19:51:00Z", seconds: 60, usual_seconds: null, url: "https://github.com/o/r/runs/audit", ...more }],
  flows: [{ name: "supply chain", path: "audit.yml", jobs: [{ id: "audit", needs: [], checks: ["audit"] }] }],
});

test("a checks step opened in the list draws its commit's workflows, read only then, and the one that waits draws the page's", async () => {
  const asked: string[] = [];
  vi.stubGlobal("fetch", async (url: string) => {
    asked.push(url);
    return new Response(JSON.stringify(commit("c1", { ended: "failed" })), { status: 200 });
  });
  const events = [
    ev("pull_request_opened", { pr_url: "https://github.com/o/r/pull/873", files: ["a"] }),
    ev("pull_request_checks", { state: "failed", failed: ["audit"], head_sha: "c1" }, 600),
    ...run(3, "fix", "fix", 90),
  ];
  show(events, null, false, commit("c2", { status: "in_progress", ended: null, seconds: null }));
  const path = steps(events);
  const line = (title: string) => screen.getByTestId(`list-step-${path.find((s) => s.title === title)!.key}`);
  expect(asked).toEqual([]);

  fireEvent.click(line("Checks failed"));
  expect(within(screen.getByTestId("list-opened")).getByText("Reading the checks…")).toBeTruthy();
  const failed = await within(screen.getByTestId("list-opened")).findByTestId("check-flows");
  expect(asked).toEqual(["/v1/pulls/t/checks?sha=c1"]);
  expect(within(failed).getByTestId("checks-together").textContent).toBe("These ran at the same time. None waited on another.");
  // The line was the first click: the workflows show at once, each closed, with no second control over them.
  expect(screen.queryByRole("button", { name: "Workflows" })).toBeNull();
  expect(within(failed).getByTestId("flow-closed-audit.yml").textContent).toBe("supply chain1 failed");

  fireEvent.click(line("Waiting for the pull request's checks"));
  const waiting = within(screen.getByTestId("list-opened")).getByTestId("check-flows");
  expect(within(waiting).getByTestId("checks-together").textContent).toContain("The review starts when every one has passed.");
  expect(within(waiting).getByTestId("flow-closed-audit.yml").textContent).toBe("supply chain1 running");
  // A step that is no round of checks draws none.
  fireEvent.click(line("Pull request #873 opened"));
  expect(within(screen.getByTestId("list-opened")).queryByTestId("check-flows")).toBeNull();
  expect(asked).toHaveLength(1);
});

test("each workflow under an opened checks step opens and closes with its arrow", async () => {
  vi.stubGlobal("fetch", async () => new Response(JSON.stringify(commit("c1", { ended: "failed" })), { status: 200 }));
  const events = [ev("pull_request_opened", { pr_url: "https://github.com/o/r/pull/873", files: ["a"] }), ev("pull_request_checks", { state: "failed", failed: ["audit"], head_sha: "c1" }, 600)];
  show(events, null, true);
  fireEvent.click(screen.getByTestId(`list-step-${steps(events).find((s) => s.title === "Checks failed")!.key}`));
  const arrow = (box: HTMLElement) => within(box).getByRole("button", { name: /supply chain/ });
  const closed = await screen.findByTestId("flow-closed-audit.yml");
  expect(arrow(closed).getAttribute("aria-expanded")).toBe("false");
  fireEvent.click(arrow(closed));
  const open = screen.getByTestId("flow-open-audit.yml");
  expect(arrow(open).getAttribute("aria-expanded")).toBe("true");
  expect(within(open).getByTestId("flow-audit")).toBeTruthy();
  fireEvent.click(arrow(open));
  expect(screen.getByTestId("flow-closed-audit.yml")).toBeTruthy();
  expect(screen.queryByTestId("flow-audit")).toBeNull();
});
