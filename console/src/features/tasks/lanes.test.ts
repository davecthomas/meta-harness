import { expect, test } from "vitest";
import type { MhEvent } from "../../api";
import { clock, lanes, planningCost, shared, statusAt, type Build, type Lane, type PlannedRun } from "./lanes";
import { rows, steps } from "./path";

const START = Date.parse("2027-01-01T10:00:00Z");
// A time so many seconds after the first planning run was made.
const when = (seconds: number): string => new Date(START + seconds * 1000).toISOString();

let position = 0;
const ev = (task: string, event_type: string, seconds: number, payload: Record<string, unknown> = {}, run_id: string | null = null): MhEvent => ({
  position: ++position, event_id: String(position), event_type, time_utc: when(seconds), source: "", actor: null, run_id, task_id: task, payload,
});
// A planning run that waits two seconds, works, and saves its plan. usd: what it spent.
const planned = (id: string, from: number, to: number, usd = 0.5): MhEvent[] => [
  ev(id, "task_created", from, { status: "queued", task_type: "plan", external_ref: `plan:g:${id}` }), ev(id, "task_admitted", from + 2), ev(id, "task_status_changed", from + 2, { from: "queued", to: "running" }),
  ev(id, "run_prompt", from + 2, { kind: "task", run_id: `${id}:run-1` }, `${id}:run-1`),
  ev(id, "attempt_finished", to - 1, { attempt: 1, tier: "plan", candidate: "", decision: "finished", spent_usd: String(usd) }, `${id}:run-1`),
  ev(id, "plan_saved", to, { goal_id: "g", version: 1, drafts: 0 }),
];
const run = (id: string, from: number, to: number, events = planned(id, from, to)): PlannedRun => ({ task_id: id, started_at: when(from), ended_at: when(to), steps: steps(events) });
// A build that is queued, then runs until it fails.
const attempt = (from: number, to: number, n: number): MhEvent[] => [
  ev("b", n === 1 ? "task_created" : "task_retried", from, { status: "queued" }), ev("b", "task_admitted", from + 5), ev("b", "task_status_changed", from + 5, { from: "queued", to: "running" }),
  ev("b", "run_prompt", from + 5, { kind: "task", run_id: `b:run-${n}` }, `b:run-${n}`),
  ev("b", "attempt_finished", to, { attempt: n, tier: "complex", candidate: "", decision: "failed", spent_usd: "1" }, `b:run-${n}`),
  ev("b", "task_status_changed", to, { from: "running", to: "failed", reason: "tests failed" }),
];
const build = (events: MhEvent[], changed = 0): Build => ({ id: "b", changed_at: when(changed), steps: steps(events) });
const drawn = (all: Lane[]) => all.map((lane) => ({ key: lane.key, tasks: lane.tasks, steps: lane.steps.map((step) => step.title) }));

test("an issue being planned has one lane, the Planner's, open while its run works", () => {
  const events = planned("p", 0, 60).slice(0, 4);
  const all = lanes([{ task_id: "p", started_at: when(0), ended_at: null, steps: steps(events) }]);
  expect(drawn(all)).toEqual([{ key: "planner-0", tasks: ["p"], steps: ["Queued", "Planning run"] }]);
  expect(all[0]).toMatchObject({ worker: "planner", start: when(0), end: null });
});

test("a build opens the Builder's lane under the Planner's, from its wait to start", () => {
  const all = lanes([run("p", 0, 60)], build([ev("b", "task_created", 360, { status: "queued" })]));
  expect(drawn(all)).toEqual([
    { key: "planner-0", tasks: ["p"], steps: ["Queued", "Planning run", "Plan saved, version 1"] },
    { key: "builder-0", tasks: ["b"], steps: ["Queued"] },
  ]);
  expect(all.map((lane) => [lane.start, lane.end])).toEqual([[when(0), when(60)], [when(360), null]]);
});

test("a build whose steps are not read yet has its lane, unless the issue is planned again since", () => {
  const first = run("p", 0, 60);
  expect(lanes([first], { id: "b", changed_at: when(300), steps: [] }).map((lane) => lane.key)).toEqual(["planner-0", "builder-0"]);
  expect(lanes([first, run("q", 900, 960)], { id: "b", changed_at: when(300), steps: [] }).map((lane) => lane.key)).toEqual(["planner-0"]);
});

test("a plan sent back stays in one Planner's lane, and each run starts a row of it", () => {
  const all = lanes([run("p", 0, 60), run("r", 70, 100), run("q", 110, 200)], build(attempt(300, 900, 1)));
  expect(all.map((lane) => lane.tasks)).toEqual([["p", "r", "q"], ["b"]]);
  expect(rows(all[0].steps).map((row) => (row.steps[0] as Lane["steps"][number]).task)).toEqual(["p", "r", "q"]);
  expect(all[0]).toMatchObject({ start: when(0), end: when(200) });
});

test("an issue planned again after a build has three lanes, then four, from the one build's steps", () => {
  const first = attempt(300, 900, 1);
  const runs = [run("p", 0, 60), run("q", 1000, 1100)];
  const again = lanes(runs, build(first, 900));
  expect(again.map((lane) => lane.key)).toEqual(["planner-0", "builder-0", "planner-1"]);
  const whole = build([...first, ...attempt(1200, 1500, 2)], 1500);
  const made = lanes(runs, whole);
  expect(made.map((lane) => lane.key)).toEqual(["planner-0", "builder-0", "planner-1", "builder-1"]);
  // No step is lost or shown twice, and the earlier lanes keep theirs.
  expect(made[1].steps.map((step) => step.key)).toEqual(again[1].steps.map((step) => step.key));
  expect([...made[1].steps, ...made[3].steps].map((step) => step.key)).toEqual(whole.steps.map((step) => step.key));
  expect(made[1].steps.every((step) => step.start < when(1000)) && made[3].steps.every((step) => step.start > when(1000))).toBe(true);
});

test("a step still open when the issue is planned again ends there, so no earlier lane counts on", () => {
  const all = lanes([run("p", 0, 60), run("q", 1000, 1100)], build(attempt(300, 900, 1).slice(0, 4)));
  expect(all[1]).toMatchObject({ worker: "builder", end: when(1000) });
  expect(all[1].steps.at(-1)).toMatchObject({ title: "Task run", end: when(1000) });
});

test("the release a merge shipped in stays with the build when the issue was planned again before it", () => {
  const events = [...attempt(300, 900, 1).slice(0, 5), ev("b", "pull_request_merged", 910, { merge_sha: "abc" }), ev("b", "shipped_version", 5000, { version: "1.2.3" })];
  const all = lanes([run("p", 0, 60), run("q", 1000, 1100)], build(events));
  expect(all.map((lane) => lane.key)).toEqual(["planner-0", "builder-0", "planner-1"]);
  expect(all[1].steps.at(-1)?.title).toBe("Shipped in 1.2.3");
});

test("events that arrive out of order, and runs listed newest first, give the same lanes", () => {
  const p = planned("p", 0, 60);
  const q = planned("q", 1000, 1100);
  const b = [...attempt(300, 900, 1), ...attempt(1200, 1500, 2)];
  const inOrder = lanes([run("p", 0, 60, p), run("q", 1000, 1100, q)], build(b));
  const mixed = lanes([run("q", 1000, 1100, [...q].reverse()), run("p", 0, 60, [...p].reverse())], build([...b.slice(4), ...b.slice(0, 4).reverse()]));
  expect(mixed).toEqual(inOrder);
});

test("an earlier build's lane says how the build stood when it was planned again", () => {
  const events = [...attempt(300, 900, 1), ...attempt(1200, 1500, 2).slice(0, 3)];
  expect(statusAt([...events].reverse(), when(1000))).toBe("failed");
  expect(statusAt(events, when(200))).toBeNull();
});

test("the time names each part, and the parts add up", () => {
  const all = lanes([run("p", 0, 48)], build([ev("b", "task_created", 348, { status: "queued" })]));
  const now = START + 1608_000;
  expect(clock(all, now, false)).toEqual({ planning: 48_000, waiting: 300_000, building: 1260_000, elapsed: 1608_000 });
  // A plan that waits counts on while its issue still waits to be built, and only then.
  expect(clock(all.slice(0, 1), START + 108_000, true)).toMatchObject({ planning: 48_000, waiting: 60_000 });
  expect(clock(all.slice(0, 1), START + 108_000, false)).toMatchObject({ waiting: 0, elapsed: 48_000 });
});

test("a run that plans several issues says how many share its cost: those it was given, then those its plan builds", () => {
  const issue = (ref: string, task_id: string | null = null) => ({ ref, title: null, task_id });
  expect(shared({ given: [issue("a"), issue("b")], created: [] })).toBe(2);
  // Its plan kept one of the two and made two more: the other is not built.
  expect(shared({ given: [issue("a", "t-a"), issue("b")], created: [issue("c"), issue("d")] })).toBe(3);
  expect(planningCost([{ usd: 0.71, issues: 2 }])).toBe("$0.71, shared by 2 issues");
  expect(planningCost([{ usd: 0.4, issues: 1 }, { usd: 0.24, issues: 1 }])).toBe("$0.64");
  expect(planningCost([{ usd: 0.4, issues: 1 }, { usd: 0.71, issues: 2 }])).toBe("$0.40, and $0.71, shared by 2 issues");
  expect(planningCost([{ usd: 0, issues: 1 }])).toBe("");
});
