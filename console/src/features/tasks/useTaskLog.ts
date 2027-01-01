import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, type MhEvent } from "../../api";
import { errorMore, errorText } from "../../components/ReadFailed";
import { fresh } from "../../data";
import { useEventStream } from "../../hooks";
import { describe, fold, taskOf, type Line, type TileFacts } from "../../terminal";
import { STEP_EVENTS } from "./path";
import { PLANNING_EVENTS } from "./planning";
import { PROVENANCE_EVENT } from "./RunProvenance";

const FIRST = 400;
const OLDER = 200;
// Every run's prompt, older runs' too: the first page holds only the newest events, and the timeline (or a ?run= link
// to an older run) would otherwise show no prompt for those runs. Every step of a task's path too, however old, so the
// picture of it is whole. turn_started too, so the header counts every turn and run, not only those on the loaded
// pages. Every run's provenance too, for the details' list of where each run came from.
const WHOLE = [...new Set(["run_prompt", "turn_started", "task_status_changed", PROVENANCE_EVENT, ...STEP_EVENTS])];
const EMPTY: TileFacts = { turn: 0, usd: 0, model: "", status: null };
const NONE: MhEvent[] = [];

// An event as a terminal line, carrying its run and its task so one run's lines can be shown alone.
function withRun(e: MhEvent): Line | null {
  const line = describe(e);
  return line ? { ...line, run: e.run_id, task: taskOf(e) } : null;
}
const asLines = (events: MhEvent[]): Line[] => events.map(withRun).filter((l): l is Line => l !== null);

// Events (or their terminal lines) added to the ones held, each once, in position order.
export function merge<T extends { position: number }>(current: T[], more: T[]): T[] {
  const held = new Set(current.map((e) => e.position));
  const added = more.filter((e) => !held.has(e.position)).sort((a, b) => a.position - b.position);
  if (!added.length) return current;
  const last = current.at(-1)?.position ?? 0;
  // A live event comes after every one held, so it needs no sort.
  if (added.every((e) => e.position > last)) return [...current, ...added];
  return [...current, ...added].sort((a, b) => a.position - b.position);
}

export interface TaskLog {
  // One task's events, oldest first. Each part of the page reads its own task's: read together, a run that ends would
  // mark the issue closed and add its cost to the build's.
  of: (taskId: string) => MhEvent[];
  // One task's status, turns and model, as its events tell them.
  facts: (taskId: string) => TileFacts;
  // Every task's terminal lines, in the order they happened.
  lines: Line[];
  // Why the newest events could not be read.
  error: { error: string; more: string } | null;
  // Where the live stream stands.
  state: string;
  loadOlder: () => Promise<void>;
  // Adds events read by someone else, such as one run's.
  add: (events: MhEvent[]) => void;
}

// The run log of the tasks a page shows: their newest events, every step of their paths however old, the older pages the
// terminal scrolls to, and the live stream. A task that joins an open page (ids grows) brings its whole story: it is read
// as a task the page opens is, and the stream starts again with it. plans: which of the ids are planning runs.
export function useTaskLog(ids: readonly string[], plans: readonly string[]): TaskLog {
  const [lines, setLines] = useState<Line[]>([]);
  const [events, setEvents] = useState<MhEvent[]>([]);
  const [from, setFrom] = useState<number | null>(null);
  const [error, setError] = useState<TaskLog["error"]>(null);
  const known = useRef(new Set<string>());
  const oldest = useRef<number | null>(null);
  // Where the stream starts again from. It drops no event: one of a task that joined can be older than it.
  const newest = useRef(0);
  const loadingOlder = useRef(false);
  const exhausted = useRef(false);
  const key = ids.join(",");
  const planning = plans.join(",");

  const take = useCallback((found: MhEvent[]) => {
    setEvents((current) => merge(current, found));
    setLines((current) => merge(current, asLines(found)));
  }, []);

  useEffect(() => {
    const joined = key.split(",").filter((id) => id && !known.current.has(id));
    if (!joined.length) return;
    const opening = !known.current.size;
    for (const id of joined) known.current.add(id);
    // What happens from here on comes on the stream, and what happened before it is read below.
    if (!opening) setFrom((now) => (now === null ? null : newest.current));
    fresh(api.events(joined, FIRST)).then(
      (page) => {
        take(page.events);
        const first = page.events[0]?.position ?? null;
        const all = page.events.length < FIRST;
        if (opening) {
          oldest.current = first;
          exhausted.current = all;
          newest.current = Math.max(newest.current, page.events.at(-1)?.position ?? 0, page.latest_position);
          setFrom(newest.current);
        } else if (!all && first !== null) {
          // Its older pages are still to read, so the terminal reads back from here again.
          oldest.current = Math.max(oldest.current ?? 0, first);
          exhausted.current = false;
        }
      },
      (err) => setError({ error: errorText(err), more: errorMore(err) }),
    );
    // A planning run's drafted tasks, its summary and the planner's work after it, with the run's reads. Asked for the
    // runs alone: a build makes thousands of tool calls.
    const runs = planning.split(",").filter((id) => joined.includes(id));
    void Promise.all([api.taskEvents(joined, WHOLE), runs.length ? api.taskEvents(runs, PLANNING_EVENTS) : []]).then(([whole, drafts]) => {
      setEvents((current) => merge(merge(current, whole), drafts));
      // The terminal takes only the prompts: older steps reach it in order, as it scrolls up.
      setLines((current) => merge(current, asLines(whole.filter((e) => e.event_type === "run_prompt"))));
    }, () => undefined);
  }, [key, planning, take]);

  // What an event changes of a task, its reviews and its spend, the store reads again by itself (changes.ts).
  const onEvent = useCallback((e: MhEvent) => {
    newest.current = Math.max(newest.current, e.position);
    take([e]);
  }, [take]);
  const state = useEventStream(from === null ? [] : [...ids], from, onEvent);

  const loadOlder = useCallback(async () => {
    if (loadingOlder.current || exhausted.current || oldest.current === null) return;
    loadingOlder.current = true;
    try {
      const page = await fresh(api.events(key.split(","), OLDER, oldest.current));
      exhausted.current = page.events.length < OLDER;
      if (page.events.length) {
        oldest.current = page.events[0].position;
        take(page.events);
      }
    } finally {
      loadingOlder.current = false;
    }
  }, [key, take]);

  const byTask = useMemo(() => {
    const found = new Map<string, MhEvent[]>();
    for (const e of events) {
      const id = taskOf(e);
      if (!id) continue;
      if (found.has(id)) found.get(id)!.push(e);
      else found.set(id, [e]);
    }
    return found;
  }, [events]);
  const of = useCallback((id: string) => byTask.get(id) ?? NONE, [byTask]);
  const facts = useCallback((id: string) => of(id).reduce(fold, EMPTY), [of]);
  const add = useCallback((found: MhEvent[]) => setEvents((current) => merge(current, found)), []);
  return { of, facts, lines, error, state, loadOlder, add };
}
