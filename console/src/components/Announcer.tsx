// Created by the meta-harness in run t-9fdeda4a70aa:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { useEffect, useRef, useState } from "react";
import { VisuallyHidden } from "@mantine/core";
import { api, goalTitle, type Goal, type Task } from "../api";
import { useData } from "../data";
import { useNeedsYou } from "../features/overview/needsYou";
import { statusOf } from "../features/tasks/shownStatus";
import { statusLabel } from "./status";

// The one live region in the app shell (docs/technical-design.md, "Accessibility checks and what they leave out"): it says each change in the work to a
// screen reader, in the words the pages already use. It decides nothing: the needs are the planner's list
// (features/overview/needsYou.ts), and the tasks and goals follow the change signal every page follows
// (data.ts), so it has no timer of its own.

const MOST = 200;
const KEPT = 10;

interface Seen {
  needs: Set<string>;
  // Each task's and goal's status words, and whether the service says it is over: nothing here decides that.
  tasks: Map<string, { words: string; over: boolean }>;
  goals: Map<string, { words: string; over: boolean }>;
}

// What changed between two readings, as sentences.
export function changes(before: Seen, now: Seen, names: { needs: Map<string, string>; tasks: Map<string, string>; goals: Map<string, string> }): string[] {
  const said: string[] = [];
  for (const key of now.needs) if (!before.needs.has(key)) said.push(`New need: ${names.needs.get(key)}`);
  for (const [id, task] of now.tasks) {
    if (task.over && before.tasks.get(id)?.over === false) said.push(`Task ${names.tasks.get(id)}: ${task.words}`);
  }
  for (const [id, goal] of now.goals) {
    if (goal.over && before.goals.get(id)?.over === false) said.push(`Goal ${names.goals.get(id)}: ${goal.words}`);
  }
  return said;
}

export function Announcer() {
  const { items } = useNeedsYou();
  const tasks = useData<Task[]>("announcer:tasks", () => api.tasks({}, 0, MOST).then((page) => page.items)).data;
  const goals = useData<Goal[]>("announcer:goals", () => api.goals([], 0, MOST).then((page) => page.items)).data;
  const last = useRef<Seen | null>(null);
  const [said, setSaid] = useState<{ id: number; text: string }[]>([]);
  const count = useRef(0);

  useEffect(() => {
    // Nothing is said until all three are read once: that first reading is only remembered.
    if (items === null || tasks === null || goals === null) return;
    const now: Seen = {
      needs: new Set(items.map((i) => i.key)),
      tasks: new Map(tasks.map((t) => [t.id, { words: statusLabel(statusOf(t)), over: !!t.standing?.over }])),
      goals: new Map(goals.map((g) => [g.id, { words: statusLabel(g.status), over: !!g.ended }])),
    };
    const names = {
      needs: new Map(items.map((i) => [i.key, i.need.what || i.title])),
      tasks: new Map(tasks.map((t) => [t.id, t.title])),
      goals: new Map(goals.map((g) => [g.id, goalTitle(g)])),
    };
    const before = last.current;
    last.current = now;
    if (!before) return;
    const fresh = changes(before, now, names).map((text) => ({ id: count.current++, text }));
    // Each sentence is its own line, added to the ones before: readings of the three lists arrive apart, and
    // a line that replaced the last could be lost before it was read.
    if (fresh.length) setSaid((was) => [...was, ...fresh].slice(-KEPT));
  }, [items, tasks, goals]);

  return (
    <VisuallyHidden role="status" aria-live="polite" data-testid="announcer">
      {said.map((s) => (
        <div key={s.id}>{s.text}</div>
      ))}
    </VisuallyHidden>
  );
}
