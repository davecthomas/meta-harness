// Created by the meta-harness in run t-9fdeda4a70aa:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { useCallback, useEffect, useRef, useState } from "react";
import { VisuallyHidden } from "@mantine/core";
import { api, goalTitle, type Goal, type Task } from "../api";
import { fresh, held, shown, useNamed, type Heard } from "../data";
import { useOpenGoals } from "../features/goals/openGoals";
import { newNeeds, useNeedsYou } from "../features/overview/needsYou";
import { statusOf } from "../features/tasks/shownStatus";
import { statusLabel } from "./status";

// The one live region in the app shell (docs/technical-design.md, Console, "Live region"): it says each change in the
// work to a screen reader, in the words the pages already use. It decides nothing: the needs are the planner's list
// (features/overview/needsYou.ts), whether a task is over is its standing's, and whether a goal ended is the goal's.
// It reads no list of every task or goal, and has no timer:
// - a need: each reading of the needs list against the last;
// - a goal: the open goals, the one read every part that shows them shares (goals/openGoals.ts). One that leaves
//   them is said from its own row, which the store reads alone when a change names the goal;
// - a task: each one a change names (data.ts `useNamed`), from its own row read through the store, against how it
//   stood before. The server lists no tasks by whether they are over, so no list could hold every one going. A task
//   it first hears of is said when its row is over and last changed when the changes that named it were made.

const KEPT = 10;
// The most tasks whose standing the region keeps: the oldest go first.
const MOST_TASKS = 500;
// How near a task's last update must be to the changes that named it, for a task first heard of that is over to be
// said: it ended with one of them, and is not an old ended task a later change named.
const ENDED_WITHIN_MS = 60_000;

// Whether a task's row last changed when the changes that named it were made, give or take ENDED_WITHIN_MS.
function changedThen(task: Task, heard: Heard): boolean {
  const at = Date.parse(task.updated_at);
  return at >= heard.first - ENDED_WITHIN_MS && at <= heard.last + ENDED_WITHIN_MS;
}

export function Announcer() {
  const { items } = useNeedsYou();
  const { goals } = useOpenGoals();
  const [said, setSaid] = useState<{ id: number; text: string }[]>([]);
  const count = useRef(0);
  // Each sentence is its own line, added to the ones before: the needs, the goals and each task arrive apart, and a
  // line that replaced the last could be lost before it was read.
  const say = useCallback((text: string) => setSaid((was) => [...was, { id: count.current++, text }].slice(-KEPT)), []);

  // The needs and the open goals as last read: null until the first reading, which is only remembered.
  const needs = useRef<Set<string> | null>(null);
  const open = useRef<Set<string> | null>(null);
  useEffect(() => {
    if (items === null) return;
    const before = needs.current;
    needs.current = new Set(items.map((i) => i.key));
    if (before) for (const i of newNeeds(items, before)) say(`New need: ${i.need.what || i.title}`);
  }, [items, say]);

  useEffect(() => {
    if (goals === null) return;
    const before = open.current;
    open.current = new Set(goals.map((g) => g.id));
    if (!before) return;
    const ended = (goal: Goal | null) => {
      if (goal?.ended) say(`Goal ${goalTitle(goal)}: ${statusLabel(goal.status)}`);
      return !!goal?.ended;
    };
    for (const id of before) {
      if (open.current.has(id)) continue;
      // The goal's row as the store holds it: a change that named it read it alone, which took it off the list. A
      // goal that left on a whole read of the list is read now; one that is gone, or did not end, says nothing.
      if (!ended(shown(api.goal(id)))) fresh(api.goal(id)).then(ended, () => undefined);
    }
  }, [goals, say]);

  // Whether each task a change named was over when last read. A task first named is going when a page read it going.
  // The store may hold one that is over from a read after it ended, so that row says nothing of how it stood before.
  const over = useRef(new Map<string, boolean>());
  const remember = (id: string, now: boolean) => {
    over.current.delete(id);
    over.current.set(id, now);
    if (over.current.size > MOST_TASKS) over.current.delete(over.current.keys().next().value!);
  };
  useNamed(({ task }) => {
    for (const [id, heard] of task) {
      const row = held("task", id) as Task | null;
      if (!over.current.has(id) && row && !row.standing?.over) remember(id, false);
      fresh(api.task(id)).then(
        (now) => {
          const was = over.current.get(id);
          const ended = !!now.standing?.over;
          remember(id, ended);
          if (ended && (was === false || (was === undefined && changedThen(now, heard)))) say(`Task ${now.title}: ${statusLabel(statusOf(now))}`);
        },
        () => undefined,
      );
    }
  });

  return (
    <VisuallyHidden role="status" aria-live="polite" data-testid="announcer">
      {said.map((s) => (
        <div key={s.id}>{s.text}</div>
      ))}
    </VisuallyHidden>
  );
}
