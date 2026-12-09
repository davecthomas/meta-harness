import { useEffect } from "react";
import { api } from "./api";
import { KINDS, query, type Kind } from "./client";
import { changed, streamIs, type Change } from "./data";
import { heard, WORK } from "./features/goals/goalSync";
import { notMovedSend } from "./action";

// The console's one stream of what changed, open while someone is signed in.
//
// The event service sends each event that changes something a page shows, with the kinds it changes and the
// task and goal it names (`shown=true` on the tail; CHANGES in src/meta_harness/events/types.py). Each is told
// to the store, which reads again exactly what it touches (data.ts). The console keeps no list of event types.

// Events that arrive together are told together: this long after the first of them.
export const SETTLE_MS = 150;

// Where the stream is opened, from the newest event on.
export function changesUrl(base = "", ticket: string | null = null): string {
  return `${base}/v1/events/tail${query({ shown: "true", from_position: -1, ticket })}`;
}

const isKind = (kind: unknown): kind is Kind => (KINDS as readonly unknown[]).includes(kind);

// What one line of the stream says changed, or null for a line that does not say.
export function changeOf(line: unknown): Change | null {
  const said = line as { changes?: unknown; task_id?: unknown; goal_id?: unknown } | null;
  if (!said || !Array.isArray(said.changes)) return null;
  return {
    kinds: said.changes.filter(isKind),
    task: typeof said.task_id === "string" && said.task_id ? said.task_id : null,
    goal: typeof said.goal_id === "string" && said.goal_id ? said.goal_id : null,
  };
}

// Tells the store a batch of changes, and sends the old signals for the pages not yet moved to the store.
function tell(batch: Change[]): void {
  void changed(batch);
  const work = batch.filter((change) => change.kinds.some((kind) => WORK.includes(kind)));
  if (work.length) heard([...new Set(work.flatMap((change) => (change.goal ? [change.goal] : [])))]);
}

// Opens the stream and keeps it open. A stream that ends is opened again with a new ticket. The store is told
// when it opens and when it ends, so it reads everything shown once at each opening and on a pace while it is
// down.
function follow(): () => void {
  let live = true;
  let stream: EventSource | null = null;
  let retry: ReturnType<typeof setTimeout> | undefined;
  let settle: ReturnType<typeof setTimeout> | undefined;
  let batch: Change[] = [];
  const open = () =>
    notMovedSend(api.streamTicket()).then(
      ({ base, ticket }) => {
        if (!live) return;
        stream = new EventSource(changesUrl(base, ticket));
        stream.onopen = () => streamIs(true);
        stream.addEventListener("event", (message) => {
          let change: Change | null = null;
          try {
            change = changeOf(JSON.parse((message as MessageEvent).data ?? "null"));
          } catch {
            // A line that cannot be read says nothing.
          }
          // An event service that does not say what changed is no stream of changes: the store keeps its pace.
          if (!change) return streamIs(false);
          batch.push(change);
          settle ??= setTimeout(() => {
            settle = undefined;
            const told = batch;
            batch = [];
            if (live) tell(told);
          }, SETTLE_MS);
        });
        stream.onerror = () => {
          streamIs(false);
          if (stream?.readyState === EventSource.CLOSED) {
            stream.close();
            retry = setTimeout(open, 2000);
          }
        };
      },
      () => {
        streamIs(false);
        if (live) retry = setTimeout(open, 5000);
      },
    );
  void open();
  return () => {
    live = false;
    clearTimeout(retry);
    clearTimeout(settle);
    stream?.close();
  };
}

// Follows what changes while someone is signed in: one stream for the whole console, opened by the app's frame.
export function useChanges(on: boolean): void {
  useEffect(() => {
    if (!on || typeof EventSource === "undefined") return;
    return follow();
  }, [on]);
}
