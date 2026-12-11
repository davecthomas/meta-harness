import type { MhEvent } from "../../api";

// A run of a task that has started and not ended.
export interface GoingRun {
  task_id: string | null;
  run_id: string;
  // What the run is for, as its prompt names it: task (the coding run), fix or review.
  kind: string;
  // When it started: the time of its prompt.
  since: string;
}

const runOf = (e: MhEvent): string => String(e.run_id ?? e.payload?.run_id ?? "");

// The runs going now, oldest first. A run records `run_prompt` before it starts, and `run_finished` and
// `attempt_finished` as it ends, each with its run id. A run with a start and no end is going. Runs are told
// apart by their id, never by the order of their events, so each of several parallel attempts, and a review
// after a coding run, counts on its own. The one reading of a run's start and end: the Steer box and the
// review banner both ask it.
export function runsGoing(events: MhEvent[]): GoingRun[] {
  const ended = new Set(events.filter((e) => e.event_type === "attempt_finished" || e.event_type === "run_finished").map(runOf));
  return [...events]
    .sort((a, b) => a.position - b.position)
    .filter((e) => e.event_type === "run_prompt" && runOf(e) && !ended.has(runOf(e)))
    .map((e) => ({ task_id: e.task_id, run_id: runOf(e), kind: String(e.payload?.kind ?? ""), since: e.time_utc }));
}
