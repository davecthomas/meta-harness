import { useMemo, useState } from "react";
import { useAdmin } from "../../components/Role";
import { waitReason } from "../tasks/WaitingToStart";
import { taskName } from "../../components/TaskName";
import { useLocation } from "react-router-dom";
import { api, goalTitle, type Goal, type Task } from "../../api";
import { goalBadge } from "../../components/Outside";
import { LeafItem, MoreLink, PastGroup, readFailed, StatusDot, TreeItem, TreeNote, useRows } from "../../components/NavTree";
import { statusOf, useNeededTasks } from "../tasks/shownStatus";

// Every goal, current and past, under Goals in the left pane. Each one opens to show its tasks.

// The most goals the pane reads, and the most of each kind it shows: the Goals page has them all.
const MOST = 200;
const SHOWN = 10;
const PAST_SHOWN = 20;
const ENDED = new Set(["met", "canceled"]);
// Read apart: the open goals, and only the newest past ones with how many there are in all, so the pane stays a
// few dozen rows and its count is true however many goals have ended.
const OPEN = ["planning", "active", "paused", "stalled", "budget_exhausted"];
const PAST = [...ENDED];

// A goal System health started to fix one of Muxxy's own defects (the planner's sysadmin audience). The left
// pane lists these apart, under System Health Goals, for the sysadmin, who alone is served them.
export const SYSTEM_GOALS = "/sysadmin/health-goals";
export const forSystemHealth = (goal: Pick<Goal, "audience">) => goal.audience === "sysadmin";

// The ids of System health's goals, so the Tasks list can leave their tasks to that section. Empty for anyone
// but the sysadmin, who is served none.
export function useSystemGoalIds(): ReadonlySet<string> {
  const admin = useAdmin();
  const { rows } = useRows(() => (admin ? api.goals([], 0, MOST).then((page) => page.items) : Promise.resolve([])), `goals:system:${admin}`);
  return useMemo(() => new Set((rows ?? []).filter(forSystemHealth).map((g) => g.id)), [rows]);
}

export const GoalHistory = () => <GoalList />;
export const SystemHealthGoals = () => <GoalList system />;

// One list for both sections, so a goal and its tasks look and act the same in each.
function GoalList({ system = false }: { system?: boolean }) {
  const { rows: open, error } = useRows(() => api.goals(OPEN, 0, MOST).then((page) => page.items), "goals");
  // One page in a list of one, as useRows reads lists: its newest goals and the count of them all.
  const { rows: pastRead } = useRows(() => api.goals(PAST, 0, PAST_SHOWN).then((page) => [page]), "goals:past");
  if (!open) return <TreeNote error={!!error}>{error ? readFailed("the goals", error) : "Loading…"}</TreeNote>;
  const mine = (g: Goal) => forSystemHealth(g) === system;
  const current = open.filter(mine);
  const past = (pastRead?.[0]?.items ?? []).filter(mine);
  const pastTotal = pastRead?.[0]?.total ?? past.length;
  const base = system ? SYSTEM_GOALS : "/goals";
  if (system && !current.length && !past.length) return <TreeNote>None yet</TreeNote>;
  return (
    <>
      {error && <TreeNote error>{readFailed("the goals", error)}</TreeNote>}
      {current.slice(0, SHOWN).map((g) => <GoalItem key={g.id} goal={g} />)}
      {current.length > SHOWN && <MoreLink to={`${base}?show=open`}>All {current.length} open goals</MoreLink>}
      {past.length > 0 && (
        <PastGroup label={`Past goals (${system ? past.length : pastTotal})`}>
          {past.map((g) => <GoalItem key={g.id} goal={g} />)}
          {(system ? false : pastTotal > past.length) && <MoreLink to={`${base}?show=ended`}>All {pastTotal} past goals</MoreLink>}
        </PastGroup>
      )}
    </>
  );
}

// One goal: its row links to its page, and it opens to list its tasks. The goal whose page is open starts open.
function GoalItem({ goal }: { goal: Goal }) {
  const path = useLocation().pathname;
  const to = `/goals/${goal.id}`;
  const [opened, setOpened] = useState(path === to);
  return (
    <TreeItem
      label={goalTitle(goal)}
      to={to}
      active={path === to}
      leftSection={<StatusDot status={goalBadge(goal)} />}
      opened={opened}
      onToggle={() => setOpened(!opened)}
    >
      <GoalTasks goalId={goal.id} />
    </TreeItem>
  );
}

// A goal's tasks in the order they ask for attention: those that need you, then those being worked on, then
// those waiting. Finished ones fold into one row at the top that says how many of all are done, so a long list of
// open ones never hides that work is done. The planner's own planning runs are left out: the goal's page
// has its plan. Read only while the goal is open. Which ones need you is the list of needs' to say (needsYou.ts).
const MOVING = new Set(["running", "in_review", "merged", "pausing", "taken_over", "ready"]);
const FINISHED = new Set(["closed", "canceled"]);

function rank(status: string): number {
  if (status === NEEDED) return 0;
  if (MOVING.has(status)) return 1;
  return 2;
}
const NEEDED = "needs_you";

// A row's hover text: the task's title, and why it waits when it does.
const waiting = (t: Task) => {
  const why = waitReason(t);
  return why ? `${t.title}. It ${why}` : t.title;
};

function GoalTasks({ goalId }: { goalId: string }) {
  const { rows, error } = useRows(() => api.tasks({ goalId }, 0, MOST).then((page) => page.items), `goal-tasks:${goalId}`);
  const needed = useNeededTasks();
  if (!rows) return <TreeNote error={!!error}>{error ? readFailed("its tasks", error) : "Loading…"}</TreeNote>;
  const tasks = rows
    .filter((t) => t.task_type !== "plan")
    .map((t) => ({ task: t, status: statusOf(t, needed) }));
  const live = tasks.filter((t) => !FINISHED.has(t.status)).sort((a, b) => rank(a.status) - rank(b.status));
  const done = tasks.filter((t) => FINISHED.has(t.status));
  const leaf = ({ task: t, status }: { task: Task; status: string }) => (
    <LeafItem key={t.id} label={taskName(t)} title={waiting(t)} to={`/tasks/${t.id}`} status={status} />
  );
  return (
    <>
      {error && <TreeNote error>{readFailed("its tasks", error)}</TreeNote>}
      {done.length > 0 && <PastGroup label={`${done.length} of ${tasks.length} done`}>{done.map(leaf)}</PastGroup>}
      {live.map(leaf)}
    </>
  );
}
