import { useMemo, useState } from "react";
import { api, type IssueProgress, type Task } from "../../api";
import { useData, useDataEach, type Data } from "../../data";
import { sayServed } from "../../said";
import type { IssueLanes, LaneRun } from "./api";
import { lanes, type Lane } from "./lanes";
import { steps, type Step } from "./path";
import { useTaskLog, type TaskLog } from "./useTaskLog";

// What a task's page shows, whichever of an issue's tasks its address names: the issue's planning runs and its build,
// as lanes, and the task the page follows, which is the one in its last lane. A task no planning run is on record for
// has no lanes, and its page follows that task alone.
export interface IssuePage {
  // The read of the task the address names: whether it is there, and why it could not be read.
  opened: Data<Task>;
  // The task the page follows. Null until the page knows which one that is.
  task: Task | null;
  // The issue's build, which the build's parts of the page show whatever the page follows. Null before there is one.
  build: Task | null;
  // The planning runs, oldest first, each followed by the reviews of its plan, with each one's row once it is read.
  runs: LaneRun[];
  rows: ReadonlyMap<string, Task>;
  lanes: Lane[];
  // Whether the newest lane is the Planner's: the issue is being planned, or its plan waits.
  planning: boolean;
  // The one issue the page is about, null on the page of a run that plans several issues or none.
  issue: IssueLanes["issue"] | null;
  // Why the issue's goal no longer has it.
  left: string | null;
  // The issue's row, as the Board draws its card. Read while it is being planned: null until then, and for an issue its
  // goal does not list. reading: the row may still come.
  row: IssueProgress | null;
  reading: boolean;
  log: TaskLog;
  // The steps of one task, from its own events alone.
  stepsOf: (taskId: string) => Step[];
}

const NO_RUNS: LaneRun[] = [];

// What moves an issue next, in the sentence its card on the Board has.
export const rowSays = (row: IssueProgress): string => sayServed(row.held_said) || row.says || "";

// Which issue's lanes a task's page asks for: the issue its address names, the one a planning run was given, or the
// one a build is for. Null for a task with no goal.
function asked(task: Task | null, issue: string | null): { issue: string } | { run: string } | null {
  if (!task?.goal_id) return null;
  if (issue) return { issue };
  if (task.task_type === "plan") return { run: task.id };
  return task.external_ref ? { issue: task.external_ref } : null;
}

export function useIssuePage(taskId: string, ref: string | null): IssuePage {
  const opened = useData(api.task(taskId));
  const own = opened.data;
  const ask = asked(own, ref);
  const answer = useData(own?.goal_id && ask ? api.lanes(own.goal_id, ask) : null);
  const found = answer.data;
  const runs = found?.runs ?? NO_RUNS;
  // Each row is read as the page's own: its status, its standing and its moves are the Task API's to say.
  const wanted = found ? [...(found.task_id ? [found.task_id] : []), ...runs.map((run) => run.task_id)] : [];
  const read = useDataEach(wanted.map((id) => api.task(id)));
  // The page waits for every row it opens with, so it never follows one task and then another. A task that joins it
  // later is drawn once its row is read.
  const settled = own !== null && (!ask || found !== null || answer.error !== null) && read.every((r) => r.data !== null || r.error !== null);
  const [ready, setReady] = useState(false);
  if (settled && !ready) setReady(true);

  const rows = new Map(read.flatMap((r) => (r.data ? [[r.data.id, r.data] as const] : [])));
  // With no planning run on record the page is its own task's, as it is for a task with no goal.
  const alone = !runs.some((run) => rows.has(run.task_id));
  const build = alone ? (own && own.task_type !== "plan" ? own : null) : found?.task_id ? rows.get(found.task_id) ?? null : null;
  const shown = alone ? NO_RUNS : runs.filter((run) => rows.has(run.task_id));
  const ids = !ready ? [] : alone ? (own ? [own.id] : []) : [...(build ? [build.id] : []), ...shown.map((run) => run.task_id)];
  const plans = alone ? (own?.task_type === "plan" ? [own.id] : []) : shown.map((run) => run.task_id);
  const log = useTaskLog(ids, plans);

  // Each task's steps, made once for each change of the log.
  const { of } = log;
  const stepsOf = useMemo(() => {
    const made = new Map<string, Step[]>();
    return (id: string): Step[] => {
      if (!made.has(id)) made.set(id, steps(of(id)));
      return made.get(id)!;
    };
  }, [of]);
  const placed = alone || !ready ? [] : lanes(
    shown.map((run) => ({ ...run, steps: stepsOf(run.task_id) })),
    build && { id: build.id, changed_at: build.status_changed_at ?? build.created_at, steps: stepsOf(build.id) },
  );
  const last = placed.at(-1);
  const planning = last?.worker === "planner";
  const followed = last ? rows.get(last.tasks.at(-1)!) ?? null : own;
  const issue = found?.issue ?? null;
  const issues = useData(own?.goal_id && issue && planning ? api.goalIssuesChecked(own.goal_id) : null);
  return {
    opened,
    task: ready ? followed : null,
    build,
    runs: shown,
    rows,
    lanes: placed,
    planning,
    issue,
    left: found?.left ?? null,
    row: (planning && issues.data?.issues.find((row) => row.ref === issue?.ref)) || null,
    reading: planning && issues.loading,
    log,
    stepsOf,
  };
}
