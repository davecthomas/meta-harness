import { useMemo } from "react";
import { api, type Goal, type Task } from "../../api";
import { forget, readNow, useData } from "../../data";
import type { Served } from "../../said";
import { needLink, raisesGoalBudget, type Need } from "../goals/needActions";

// What needs the operator, as one list with one count, decided in one place: the planner's GET /v1/needs
// (planner/needs.py). The Overview's list and tile, the header's inbox and the buttons on the report's rows
// all read the one copy the store keeps (api.ts `needs`), so they never disagree and they change together. Nothing in the console
// decides whether something needs the operator, or what is asked: it draws what the list says. The tasks
// and goals are read beside it only to draw more about an item (a failure's diagnosis, a budget's figures).
//
// What is not in it, on purpose: an agent's review in progress, which the operator may join but need not; and
// the kill switch, which has its own banner on every page. A need about something an outside system holds (a
// task whose standing says so, a base whose repo says so) is kept apart, as waiting: it asks nothing until the
// system is back, so no page counts it, lists it as an ask or offers its button. And for a sysadmin, what Muxxy
// did on its own (informs): the planner decides each item (planner/informs.py), it asks nothing, and no page
// counts it; it leaves the Inbox once it is read.

// One thing that needs the operator, as the planner serves it.
export interface ServerNeed extends Need {
  key: string;
  // What it asks, in a word or three; what it is about; and one sentence on why.
  asks: string;
  title: string;
  since: string;
  goal_id: string;
  // Every goal the need is about, when several goals share it: the one need for a GitHub permission that each
  // goal acting as that connection waits on (planner/needs.py one_each). goal_id names only the first.
  goal_ids?: string[];
  goal: string;
  label: string;
  // The need's sentence as the planner serves it, with who wrote its raw: what a row draws in place of `what`.
  said?: Partial<Served>;
  // On a need in the served `waiting` list: the outside system that holds what it is about.
  held_by?: string;
}

// One thing that happened that a sysadmin should know, as the planner serves it: what it is about, what
// happened (or nothing more), where to read more (a console path, or a page outside it), whether it shows as a
// notification the moment it arrives, and when.
export interface InformItem {
  key: string;
  kind: string;
  title: string;
  what: string;
  said?: Partial<Served>;
  to: string;
  href: string;
  notify?: boolean;
  notification_id?: string;
  at: string;
}

export interface NeedsYouItem {
  key: string;
  // What it asks for, in a word or three: the label the item leads with.
  action: string;
  // What it is about: the task's or goal's title.
  title: string;
  to: string;
  // Why it is here and what to do, as a sentence or two.
  detail: string;
  // The served sentence for `detail`, so a row draws it once and keeps the rest under Details.
  said?: Partial<Served>;
  // A page outside the console that settles it, such as the pull request to merge.
  href?: string;
  hrefLabel?: string;
  // What it is about, for a page that offers the action inline.
  task?: Task;
  goal?: Goal;
  // Since when it has waited, when the supervisor said.
  since?: string;
  // The need as served: its action is the button a page offers for it.
  need: ServerNeed;
  // The outside system that holds what it is about (components/Outside.tsx), when one does.
  system?: string;
}

// The most tasks read beside the list, to draw more about an item.
const MOST = 200;

// One need as a row: named by what it asks, with where to go for it. tasks and goals only add to what is
// drawn; an item is in the list because the planner's list holds it, whether or not they were read.
function item(need: ServerNeed, tasks: Map<string, Task>, goals: Map<string, Goal>): NeedsYouItem {
  const task = need.task_id ? tasks.get(need.task_id) : undefined;
  const goal = need.goal_id ? goals.get(need.goal_id) : undefined;
  const pr = need.action === "merge" && need.pr_url && /^https?:/.test(need.pr_url) ? need.pr_url : undefined;
  return {
    // The keys a row has always had: a task's, and a goal's budget's (raisesGoalBudget).
    key: need.task_id ? `task-${need.task_id}` : raisesGoalBudget(need.action) ? `goal-${need.goal_id}` : need.key,
    action: need.asks,
    title: need.title || need.goal,
    // A need about a goal opens its page at the need: in the tab it belongs to, at its own card when it has one.
    to: need.task_id ? `/tasks/${need.task_id}` : needLink(need.goal_id, need.action ?? "", need.key),
    detail: need.what,
    said: need.said,
    href: pr,
    hrefLabel: pr ? "Open the pull request" : undefined,
    task,
    goal,
    since: need.since || undefined,
    need,
    // The outside system that holds it, as the planner served it: the console decides nothing here.
    system: need.held_by || undefined,
  };
}

// The one list, as rows. needs: the planner's; tasks and goals: read beside it, for what each row draws.
export function needsYouItems(needs: ServerNeed[], tasks: Task[] = [], goals: Goal[] = []): NeedsYouItem[] {
  const byTask = new Map(tasks.map((t) => [t.id, t]));
  const byGoal = new Map(goals.map((g) => [g.id, g]));
  return needs.map((need) => item(need, byTask, byGoal));
}

// Regrouping a health decision can change its list key. Only the server can announce that decision.
export function newNeeds(items: NeedsYouItem[], seen: Set<string>): NeedsYouItem[] {
  return items.filter((item) => !item.need.selection && !seen.has(item.key));
}

// The line under the count: what it is made of, by what each asks for, so it is never a bare number.
export function needsYouNote(items: NeedsYouItem[] | null): string {
  if (items === null) return "";
  if (!items.length) return "Nothing needs you.";
  const counts = new Map<string, number>();
  for (const item of items) counts.set(item.action, (counts.get(item.action) ?? 0) + 1);
  return `${[...counts].map(([action, n]) => `${n} to ${action.charAt(0).toLowerCase()}${action.slice(1)}`).join(", ")}.`;
}

// The list every page shares (data.ts): read once, and told to whoever is showing it.
// items: what needs the operator. waiting: what would, were an outside system not holding it.
// informs: what happened that a sysadmin should know, which asks nothing. Marking one read is a send
// (api.markInformsRead) whose answer takes it out of this list.
type Held = { items: NeedsYouItem[]; waiting: NeedsYouItem[]; informs: InformItem[] };

// Only for what a row draws: a failed read of either leaves the rows plainer, not missing. The tasks read are the
// ones the needs name, so a row draws exactly the task the list asks about.
const needTasks = (ids: string[]) => api.tasks({ ids }, 0, MOST);
const needGoals = () => api.openGoals();

// Forgets the list: for tests, so one test's list is not the next one's.
export function forgetNeeds(): void {
  forget();
}

// The list as it is now: the one shared copy. The store reads it again when a change to the needs or to the
// configuration is told, in view or not, since a new item notifies the person. A read that fails keeps the
// list it had and says why, with what the error said of itself as `more`, for Details. reload reads it again now,
// for a Try again button.
export function useNeedsYou(): { items: NeedsYouItem[] | null; waiting: NeedsYouItem[]; informs: InformItem[]; error: string | null; more?: string; reload: () => void } {
  const now = useData(api.needs());
  const ids = useMemo(
    () => [...new Set([...(now.data?.needs ?? []), ...(now.data?.waiting ?? [])].flatMap((need) => (need.task_id ? [need.task_id] : [])))].sort(),
    [now.data],
  );
  // The ids are in the path, so the store keeps the last answer while a new list of ids is read.
  const tasks = useData(now.data && ids.length ? needTasks(ids) : null, { keep: true });
  const goals = useData(needGoals());
  // The rows wait for the tasks and goals they draw from, read or failed, so no row is drawn twice.
  const ready = !goals.loading && (ids.length === 0 || tasks.data !== null || tasks.error !== null);
  const held = useMemo<Held | null>(() => {
    if (!now.data || !ready) return null;
    const of = (needs: ServerNeed[]) => needsYouItems(needs, tasks.data?.items ?? [], goals.data?.items ?? []);
    return { items: of(now.data.needs), waiting: of(now.data.waiting ?? []), informs: now.data.informs ?? [] };
  }, [now.data, ready, tasks.data, goals.data]);
  return { items: held?.items ?? null, waiting: held?.waiting ?? [], informs: held?.informs ?? [], error: now.error, more: now.more, reload: () => void readNow(api.needs()) };
}

// Whether a need is about this goal: one of the goals the planner names for it (goal_ids), else its one goal.
// Every page that picks a goal's needs from the shared list asks this, so a need several goals share shows on
// each goal's page.
export function aboutGoal(need: Pick<ServerNeed, "goal_id" | "goal_ids">, goalId: string): boolean {
  return (need.goal_ids ?? [need.goal_id]).includes(goalId);
}

// What one goal needs now, from these rows of the shared list.
export function needsOfGoal(items: readonly NeedsYouItem[] | null, goalId: string): ServerNeed[] {
  return (items ?? []).filter((i) => aboutGoal(i.need, goalId)).map((i) => i.need);
}

// The outside system that holds what a need is about, for a page that got the need another way (a goal's own
// panel): the same need in the shared list's waiting part. Undefined when nothing holds it.
export function useWaitingNeeds(): (need: Need, goalId: string) => string | undefined {
  const { waiting } = useNeedsYou();
  return (need, goalId) =>
    waiting.find((w) => aboutGoal(w.need, goalId) && (need.task_id ? w.need.task_id === need.task_id : !w.need.task_id && w.need.action === need.action && w.need.ref === need.ref))?.system;
}

// The page outside Muxxy that a task's need opens, as the planner serves it, such as the GitHub App's own page for a
// sysadmin. Undefined when the task has no such need for this person.
export function useTaskLink(taskId: string): string | undefined {
  const { items } = useNeedsYou();
  return items?.find((i) => i.need.task_id === taskId)?.need.link;
}

// The outside system a goal waits on, when all the list holds about it is waiting. Undefined otherwise.
export function useWaitingGoals(): (goalId: string) => string | undefined {
  const { items, waiting } = useNeedsYou();
  return (goalId) => (needsOfGoal(items, goalId).length ? undefined : waiting.find((w) => aboutGoal(w.need, goalId))?.system);
}

// What one goal needs now, from the shared list: the buttons for a row about it, wherever the row is.
export function useGoalNeeds(): (goalId: string) => ServerNeed[] {
  const { items } = useNeedsYou();
  return (goalId) => needsOfGoal(items, goalId);
}
