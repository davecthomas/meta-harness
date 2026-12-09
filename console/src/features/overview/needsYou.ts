import { useEffect, useMemo } from "react";
import { api, type Goal, type Task } from "../../api";
import { call, listed, read } from "../../client";
import { forget, put, readNow, shown, useData } from "../../data";
import type { Served } from "../../said";
import { needLink, type Need } from "../goals/needActions";

// What needs the operator, as one list with one count, decided in one place: the planner's GET /v1/needs
// (planner/needs.py). The Overview's list and tile, the header's inbox and the buttons on the report's rows
// all read the copy kept here, so they never disagree and they change together. Nothing in the console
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
  goal: string;
  label: string;
  // The need's sentence as the planner serves it, with who wrote its raw: what a row draws in place of `what`.
  said?: Partial<Served>;
  // On a need in the served `waiting` list: the outside system that holds what it is about.
  held_by?: string;
}

// One thing Muxxy did on its own, as the planner serves it: what it is about, what happened, where to read
// more (a console path, or a page outside it), and when.
export interface InformItem {
  key: string;
  kind: string;
  title: string;
  what: string;
  said?: Partial<Served>;
  to: string;
  href: string;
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

// The goals read beside the list, to draw more about an item, and how often the list is read again.
export const NEEDS_YOU_GOALS = ["planning", "active", "budget_exhausted", "stalled"];
export const NEEDS_YOU_POLL_MS = 30_000;
const MOST = 200;

// One need as a row: named by what it asks, with where to go for it. tasks and goals only add to what is
// drawn; an item is in the list because the planner's list holds it, whether or not they were read.
function item(need: ServerNeed, tasks: Map<string, Task>, goals: Map<string, Goal>): NeedsYouItem {
  const task = need.task_id ? tasks.get(need.task_id) : undefined;
  const goal = need.goal_id ? goals.get(need.goal_id) : undefined;
  const pr = need.action === "merge" && need.pr_url && /^https?:/.test(need.pr_url) ? need.pr_url : undefined;
  return {
    // The keys a row has always had: a task's, and a goal's budget's.
    key: need.task_id ? `task-${need.task_id}` : need.action === "raise_budget" ? `goal-${need.goal_id}` : need.key,
    action: need.asks,
    title: need.title || need.goal,
    // A need about a goal opens its page at the need, in the tab it belongs to.
    to: need.task_id ? `/tasks/${need.task_id}` : need.goal_id && need.action ? needLink(need.goal_id, need.action) : `/goals/${need.goal_id}`,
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
// informs: what Muxxy did on its own, for a sysadmin, which asks nothing.
type Held = { items: NeedsYouItem[]; waiting: NeedsYouItem[]; informs: InformItem[] };
type NeedsServed = { needs: ServerNeed[]; waiting?: ServerNeed[]; informs?: InformItem[] };

// The planner serves what needs the operator and, apart, what an outside system holds (needs.py): the console
// sorts nothing itself. Read in view or not, since a new item notifies the person.
const NEEDS = read<NeedsServed>(
  "/v1/needs",
  {
    on: ["needs"],
    always: true,
    every: { ms: NEEDS_YOU_POLL_MS, why: "as before changes were told by kind: whether every need has an event that names it is not yet checked" },
  },
  (r: NeedsServed) => ({ needs: listed<ServerNeed>(r, "needs"), waiting: r.waiting ?? [], informs: r.informs ?? [] }),
);
// Only for what a row draws: a failed read of either leaves the rows plainer, not missing.
const needTasks = () => api.tasks({ hasIt: "operator" }, 0, MOST);
const needGoals = () => api.goals(NEEDS_YOU_GOALS, 0, MOST);

// Reads the list again now, for every page showing it. Called after anything the operator does that can
// change what needs them, so each place that shows it changes at once and together.
export function reloadNeeds(): Promise<void> {
  return Promise.all([readNow(NEEDS), readNow(needTasks()), readNow(needGoals())]).then(() => undefined);
}

// Marks informing items read, so they leave the Inbox: at once here, and for good once the planner keeps it.
// A failed write leaves them listed, to be read again.
// The informing items read in this tab: left out of every read until the planner stops serving them, so a read
// that crossed the write never lists them again.
const readHere = new Set<string>();

function unread(served: InformItem[]): InformItem[] {
  const keys = new Set(served.map((i) => i.key));
  for (const key of [...readHere]) if (!keys.has(key)) readHere.delete(key);
  return served.filter((i) => !readHere.has(i.key));
}

export async function readInforms(keys: string[]): Promise<void> {
  if (!keys.length) return;
  for (const key of keys) readHere.add(key);
  const held = shown(NEEDS);
  if (held) put(NEEDS, { ...held, informs: (held.informs ?? []).filter((i) => !readHere.has(i.key)) });
  try {
    await call("/v1/sysadmin/informs/read", { method: "POST", body: JSON.stringify({ keys }) });
  } catch {
    // Not kept: they are listed again by the read below, and opening one again marks it again.
    for (const key of keys) readHere.delete(key);
  }
  // A read begun before the write would list them again: the store answers with one that began after it.
  await reloadNeeds();
}

// Forgets the list: for tests, so one test's list is not the next one's.
export function forgetNeeds(): void {
  forget();
  readHere.clear();
}

// The list as it is now: the one shared copy, read again every NEEDS_YOU_POLL_MS, in view or not, since a new
// item notifies the person, and whenever `refresh` changes. A read that fails keeps the list it had and says why.
export function useNeedsYou(refresh = 0): { items: NeedsYouItem[] | null; waiting: NeedsYouItem[]; informs: InformItem[]; error: string | null; reload: () => void } {
  const now = useData(NEEDS);
  const tasks = useData(needTasks());
  const goals = useData(needGoals());
  useEffect(() => {
    if (refresh) void reloadNeeds();
  }, [refresh]);
  // The rows wait for the tasks and goals they draw from, read or failed, so no row is drawn twice.
  const ready = !tasks.loading && !goals.loading;
  const held = useMemo<Held | null>(() => {
    if (!now.data || !ready) return null;
    const of = (needs: ServerNeed[]) => needsYouItems(needs, tasks.data?.items ?? [], goals.data?.items ?? []);
    return { items: of(now.data.needs), waiting: of(now.data.waiting ?? []), informs: unread(now.data.informs ?? []) };
  }, [now.data, ready, tasks.data, goals.data]);
  return { items: held?.items ?? null, waiting: held?.waiting ?? [], informs: held?.informs ?? [], error: now.error, reload: () => void reloadNeeds() };
}

// The outside system that holds what a need is about, for a page that got the need another way (a goal's own
// panel): the same need in the shared list's waiting part. Undefined when nothing holds it.
export function useWaitingNeeds(): (need: Need, goalId: string) => string | undefined {
  const { waiting } = useNeedsYou();
  return (need, goalId) =>
    waiting.find((w) => w.need.goal_id === goalId && (need.task_id ? w.need.task_id === need.task_id : !w.need.task_id && w.need.action === need.action && w.need.ref === need.ref))?.system;
}

// The outside system a goal waits on, when all the list holds about it is waiting. Undefined otherwise.
export function useWaitingGoals(): (goalId: string) => string | undefined {
  const { items, waiting } = useNeedsYou();
  return (goalId) => ((items ?? []).some((i) => i.need.goal_id === goalId) ? undefined : waiting.find((w) => w.need.goal_id === goalId)?.system);
}

// What one goal needs now, from the shared list: the buttons for a row about it, wherever the row is.
export function useGoalNeeds(): (goalId: string) => ServerNeed[] {
  const { items } = useNeedsYou();
  return (goalId) => (items ?? []).filter((i) => i.need.goal_id === goalId).map((i) => i.need);
}
