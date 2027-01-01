import type { MhEvent } from "../../api";
import { money } from "../../display";
import type { LaneRun } from "./api";
import { totals, type Step } from "./path";

// An issue's work as lanes, one for each time it changes hands: the Planner's planning runs, then the Builder's build,
// and again when it is planned after a build. What is inside a lane is path.ts's: steps() makes each task's steps, from
// that task's events alone, and rows() draws them. This only places them.

export type Worker = "planner" | "builder";

// A step and the task it belongs to: one lane can hold several runs, and one build can fill several lanes.
export type LaneStep = Step & { task: string };

// key: the same for as long as the page is open, since lanes are only added after the last. tasks: whose steps it
// holds, oldest first. end: null while a step of it is still going.
export interface Lane {
  key: string;
  worker: Worker;
  tasks: string[];
  steps: LaneStep[];
  start: string;
  end: string | null;
}

// A planning run, or the review of its plan, with the steps of its own events.
export type PlannedRun = Pick<LaneRun, "task_id" | "started_at" | "ended_at"> & { steps: Step[] };

// The issue's build with the steps of its own events. changed_at: when its status last changed, which places the build
// before its events are read.
export interface Build {
  id: string;
  changed_at: string;
  steps: Step[];
}

interface Part {
  worker: Worker;
  task: string;
  steps: Step[];
  start: string;
  end: string | null;
}

const at = (time: string): number => Date.parse(time);

// The steps of work that stopped when another task took over: what was still open then ended then.
function closed(steps: Step[], over: string): Step[] {
  return steps.map((step) => {
    if (at(step.start) > at(over)) return step.end ? step : { ...step, end: step.start };
    return step.end && at(step.end) <= at(over) ? step : { ...step, end: over };
  });
}

// The lanes of one issue, oldest first. A build made over keeps its task, so its steps are cut where each later planning
// run starts: what it did before the cut is one Builder's lane, and what it does after is the next. The release a merge
// shipped in comes long after the merge and stays with it.
export function lanes(runs: PlannedRun[], build?: Build | null): Lane[] {
  const planned = [...runs].sort((a, b) => at(a.started_at) - at(b.started_at));
  const parts: Part[] = [];
  let left = build?.steps ?? [];
  const built = (steps: Step[], start: string): void => {
    parts.push({ worker: "builder", task: build!.id, steps, start, end: null });
  };
  for (const run of planned) {
    const next = left.findIndex((step) => step.kind !== "shipped" && at(step.start) >= at(run.started_at));
    const before = next < 0 ? left : left.slice(0, next);
    if (before.length) built(before, before[0].start);
    left = left.slice(before.length);
    parts.push({ worker: "planner", task: run.task_id, steps: run.steps, start: run.started_at, end: run.ended_at });
  }
  const last = planned.at(-1);
  const unread = !!build && !build.steps.length && (!last || at(build.changed_at) >= at(last.started_at));
  if (left.length) built(left, left[0].start);
  else if (unread) built([], build.changed_at);

  const out: Lane[] = [];
  parts.forEach((part, i) => {
    const over = parts[i + 1]?.start;
    const steps = (over ? closed(part.steps, over) : part.steps).map((step) => ({ ...step, task: part.task }));
    const lane = out.at(-1);
    if (lane?.worker === part.worker) {
      lane.tasks.push(part.task);
      lane.steps.push(...steps);
      lane.end = ended(steps, part.end);
    } else {
      const key = `${part.worker}-${out.filter((l) => l.worker === part.worker).length}`;
      out.push({ key, worker: part.worker, tasks: [part.task], steps, start: steps[0]?.start ?? part.start, end: ended(steps, over ?? part.end) });
    }
  });
  return out;
}

// When the newest of these steps ended, null while one is still going. recorded: what the task's row says, for a task
// whose steps are not read yet.
function ended(steps: Step[], recorded: string | null): string | null {
  const last = steps.at(-1);
  if (!last) return recorded;
  return steps.some((step) => !step.end) ? null : last.end;
}

// The status a build stood in when a later planning run started: its row says only where it stands now.
export function statusAt(events: MhEvent[], when: string): string | null {
  const before = events.filter((e) => e.event_type === "task_status_changed" && at(e.time_utc) < at(when));
  return before.length ? String(before.reduce((a, b) => (b.position > a.position ? b : a)).payload?.to ?? "") || null : null;
}

// How long each part of the work took, in ms. Waiting is the time between two lanes, and the time since the last one
// while the issue still waits to be built (waits). elapsed is the three together.
export function clock(all: Lane[], now: number, waits: boolean): { elapsed: number; planning: number; waiting: number; building: number } {
  const spent = { planner: 0, builder: 0 };
  let waiting = 0;
  all.forEach((lane, i) => {
    const end = lane.end ? at(lane.end) : now;
    const next = all[i + 1];
    spent[lane.worker] += Math.max(0, end - at(lane.start));
    if (next) waiting += Math.max(0, at(next.start) - end);
    else if (waits && lane.end) waiting += Math.max(0, now - end);
  });
  return { elapsed: spent.planner + spent.builder + waiting, planning: spent.planner, waiting, building: spent.builder };
}

// How many issues share a run's cost: those its plan builds. Once it created issues, its plan is approved, and it builds
// those and each issue it kept, which has a build. Until then it is the issues the run was given.
export function shared(run: Pick<LaneRun, "given" | "created">): number {
  if (!run.created.length) return run.given.length;
  return new Set([...run.created, ...run.given.filter((issue) => issue.task_id)].map((issue) => issue.ref)).size;
}

// What a task's steps in a lane cost, the planner's own work after a run included.
export const costOf = (lane: Lane, task: string): number => totals(lane.steps.filter((step) => step.task === task)).usd;

// What planning cost, with the runs that several issues share said apart: "$0.71, shared by 2 issues". "" before any
// cost is known.
export function planningCost(runs: { usd: number; issues: number }[]): string {
  const sums = new Map<number, number>();
  for (const { usd, issues } of runs) if (usd > 0) sums.set(Math.max(1, issues), (sums.get(Math.max(1, issues)) ?? 0) + usd);
  return [...sums].map(([issues, usd]) => (issues > 1 ? `${money(usd)}, shared by ${issues} issues` : money(usd))).join(", and ");
}
