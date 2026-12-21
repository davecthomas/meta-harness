import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { Anchor, Badge, Group, Paper, Text } from "@mantine/core";
import { api, type MhEvent, type Task } from "../api";
import { statusColor } from "../theme";
import { statusLabel } from "./status";
import { heldBy } from "./Outside";
import { statusOf } from "../features/tasks/shownStatus";
import { useEventStream, useSettled } from "../hooks";
import { PrLink } from "./ui";
import { describe, fold, taskOf, type Line, type TileFacts } from "../terminal";
import { Terminal } from "./Terminal";
import { money } from "../display";
import { useData } from "../data";

export type TileSize = 1 | 4 | 16 | 32;
const KEEP = 300;
const BACKLOG: Record<TileSize, number> = { 1: 200, 4: 80, 16: 40, 32: 30 };
const EMPTY: TileFacts = { turn: 0, usd: 0, model: "", status: null };

// Every `run_prompt` of each task, oldest first. A failed read shows the tiles without them rather
// than holding the tiles back.
async function runPrompts(ids: string[]): Promise<Map<string, MhEvent[]>> {
  const found = new Map<string, MhEvent[]>();
  try {
    for (const e of await api.taskEvents(ids, ["run_prompt"])) {
      const id = taskOf(e);
      if (e.event_type !== "run_prompt" || !id) continue;
      found.set(id, [...(found.get(id) ?? []), e]);
    }
  } catch {
    // The tiles' own events still show.
  }
  return found;
}

const isPrompt = (e: MhEvent) => e.event_type === "run_prompt";

type EventPage = { events: MhEvent[]; latest_position: number };

// One tile's newest events, read through the store when the tile comes into view. It hands the grid the first
// answer read since then, so a tile that comes back shows what is new, and draws nothing itself.
function Backlog({ id, size, onRead }: { id: string; size: TileSize; onRead: (id: string, page: EventPage) => void }) {
  const [since] = useState(() => Date.now());
  const { data, readAt } = useData(api.events([id], BACKLOG[size]));
  useEffect(() => {
    if (data && readAt !== null && readAt >= since) onRead(id, data);
  }, [data, readAt, since, id, onRead]);
  return null;
}

// A tile's line for an event, knowing its run, so a run's prompt can follow the run's output.
function lineOf(e: MhEvent): Line | null {
  const line = describe(e);
  if (!line) return null;
  const run = e.run_id ?? (typeof e.payload?.run_id === "string" ? e.payload.run_id : null);
  return { ...line, run };
}

// What a tile shows: its newest output, headed by the prompt of each run that output belongs to,
// and always the newest run's prompt. The prompts are kept apart from the trimmed output, so a
// long run's prompt stays at the top of the tile however far its output runs on.
function tileLines(output: Line[], prompts: Line[]): Line[] {
  const runs = new Set(output.map((l) => l.run).filter((r): r is string => !!r));
  const first = output[0]?.position ?? Number.MAX_SAFE_INTEGER;
  const newest = prompts[prompts.length - 1];
  const shown = prompts.filter((p) => p === newest || (p.run && runs.has(p.run)) || p.position >= first);
  return [...shown, ...output].sort((a, b) => a.position - b.position);
}

// Terminal tiles for running tasks. Only tiles on screen stream: the grid keeps one event stream
// open for exactly the visible tasks, reopened half a second after scrolling stops. A tile that
// scrolls into view first loads its recent events and its runs' prompts, then joins the stream; a
// tile off screen keeps what it showed. Each tile drops events it has already shown, by position.
export function TileGrid(props: { tasks: Task[]; size: TileSize; needed?: ReadonlySet<string>; onStreamState?: (s: string) => void }) {
  const [visible, setVisible] = useState<string[]>([]);
  const [lines, setLines] = useState<Record<string, Line[]>>({});
  const [facts, setFacts] = useState<Record<string, TileFacts>>({});
  const lastPosition = useRef<Record<string, number>>({});
  // Each tile's newest output lines and its runs' prompt lines, which tileLines puts together.
  const output = useRef<Record<string, Line[]>>({});
  const prompts = useRef<Record<string, Line[]>>({});
  const observer = useRef<IntersectionObserver | null>(null);
  const shown = useRef<Set<string>>(new Set());

  // React attaches each tile (calling `watch`) before effects run, so the observer is made on first use.
  const visibility = useCallback(() => {
    if (!observer.current) {
      observer.current = new IntersectionObserver((entries) => {
        for (const entry of entries) {
          const id = (entry.target as HTMLElement).dataset.taskId!;
          if (entry.isIntersecting) shown.current.add(id);
          else shown.current.delete(id);
        }
        setVisible([...shown.current].sort());
      });
    }
    return observer.current;
  }, []);

  useEffect(() => () => observer.current?.disconnect(), []);

  const watch = useCallback((node: HTMLElement | null) => {
    if (node) visibility().observe(node);
  }, [visibility]);

  const settled = useSettled(visible, 500);
  // The tiles in view whose backlog has been shown since they came into view, and the read of the prompts of
  // each tile still waiting for it.
  const loaded = useRef<Set<string>>(new Set());
  const prompted = useRef<Map<string, Promise<Map<string, MhEvent[]>>>>(new Map());
  // Told when a backlog has been shown, so the grid draws again with one tile fewer waiting.
  const [, backlogShown] = useState(0);

  // When the visible set settles, the tiles that just came into view read their backlog, and the prompts of
  // their runs together; a tile that left forgets it had one, so it reads it again when it comes back.
  useEffect(() => {
    for (const id of [...loaded.current]) if (!settled.includes(id)) loaded.current.delete(id);
    const fresh = settled.filter((id) => !loaded.current.has(id) && !prompted.current.has(id));
    for (const id of [...prompted.current.keys()]) if (!settled.includes(id)) prompted.current.delete(id);
    // A long run's backlog no longer reaches back to its prompt, so the prompts are read apart.
    if (fresh.length) {
      const read = runPrompts(fresh);
      for (const id of fresh) prompted.current.set(id, read);
    }
  }, [settled]);

  // A tile's backlog arrived: it shows it with its runs' prompts, and the stream joins once every tile in view
  // has its own.
  const backlogRead = useCallback(async (id: string, page: EventPage) => {
    const found = await (prompted.current.get(id) ?? Promise.resolve(new Map<string, MhEvent[]>()));
    if (loaded.current.has(id) || !prompted.current.has(id)) return;
    const byPosition = new Map<number, MhEvent>();
    for (const e of [...(found.get(id) ?? []), ...page.events.filter(isPrompt)]) byPosition.set(e.position, e);
    prompts.current[id] = [...byPosition.values()]
      .sort((a, b) => a.position - b.position)
      .map(lineOf)
      .filter((l): l is Line => l !== null);
    output.current[id] = page.events
      .filter((e) => !isPrompt(e))
      .map(lineOf)
      .filter((l): l is Line => l !== null)
      .slice(-KEEP);
    setLines((current) => ({ ...current, [id]: tileLines(output.current[id], prompts.current[id]) }));
    setFacts((current) => ({ ...current, [id]: page.events.reduce(fold, EMPTY) }));
    const newest = page.events.length ? page.events[page.events.length - 1].position : 0;
    lastPosition.current[id] = Math.max(newest, page.latest_position);
    loaded.current.add(id);
    prompted.current.delete(id);
    backlogShown((n) => n + 1);
  }, []);

  const waiting = settled.filter((id) => !loaded.current.has(id));
  const from = settled.length && !waiting.length ? Math.min(...settled.map((id) => lastPosition.current[id] ?? 0)) : null;

  const onEvent = useCallback((e: MhEvent) => {
    const id = taskOf(e);
    if (!id || e.position <= (lastPosition.current[id] ?? 0)) return;
    lastPosition.current[id] = e.position;
    setFacts((current) => ({ ...current, [id]: fold(current[id] ?? EMPTY, e) }));
    const line = lineOf(e);
    if (!line) return;
    if (isPrompt(e)) prompts.current[id] = [...(prompts.current[id] ?? []), line];
    else output.current[id] = [...(output.current[id] ?? []), line].slice(-KEEP);
    const next = tileLines(output.current[id] ?? [], prompts.current[id] ?? []);
    setLines((current) => ({ ...current, [id]: next }));
  }, []);

  const streamIds = useMemo(() => (from === null ? [] : settled), [settled, from]);
  const state = useEventStream(streamIds, from, onEvent);
  const report = props.onStreamState;
  useEffect(() => report?.(state), [state, report]);

  return (
    <div className={`tiles up-${props.size}`} data-visible={visible.length} data-streaming={settled.length}>
      {waiting.map((id) => <Backlog key={id} id={id} size={props.size} onRead={backlogRead} />)}
      {props.tasks.map((t) => {
        const f = facts[t.id] ?? EMPTY;
        // The status every page shows (shownStatus.ts). The tile's stream can be a moment ahead of the list's
        // read: until the list reads again, the tile shows the new status as it is.
        const live = f.status;
        const status = !live || live === t.status ? statusOf(t, props.needed) : heldBy(t) ? "waits_outside" : live;
        return (
          <Paper component="section" className="tile" p={0} key={t.id} data-task-id={t.id} ref={watch}>
            <header>
              <Anchor component={Link} to={`/tasks/${t.id}`} className="title" fw={600} size="sm" truncate="end" title={t.title}>{t.name || t.title}</Anchor>
              <Group className="facts" gap={8} wrap="wrap">
                <Badge size="xs" variant="light" color={statusColor(status)} tt="none">{statusLabel(status)}</Badge>
                {props.size !== 32 && <Text size="xs" c="dimmed" ff="monospace">{t.repo.split("/").pop()}</Text>}
                {t.pr_url && <PrLink url={t.pr_url} size="xs" />}
                <Text size="xs" c="dimmed">turn {f.turn}</Text>
                <Text size="xs" c="dimmed">{money(f.usd)}</Text>
                {props.size <= 4 && f.model && <Text size="xs" c="dimmed" ff="monospace">{f.model}</Text>}
              </Group>
            </header>
            <Terminal lines={lines[t.id] ?? []} />
          </Paper>
        );
      })}
    </div>
  );
}
