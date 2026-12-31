import { useEffect } from "react";
import { api } from "./api";
import { forbidden, KINDS, query, type Kind } from "./client";
import { changed, streamIs, type Change } from "./data";
import { won } from "./wins";

// The console's one stream of what changed, open while someone is signed in.
//
// The event service sends each event that changes something a page shows, with the kinds it changes and the
// task and goal it names (`shown=true` on the tail; CHANGES in src/meta_harness/events/types.py). Each is told
// to the store, which reads again exactly what it touches (data.ts). The console keeps no list of event types.
// A line also says whether its event is a win, which the logo plays at (wins.ts).

// Events that arrive together are told together: this long after the first of them.
export const SETTLE_MS = 150;

// Where the stream is opened: just after the event at `from`, or from the newest event on when `from` is below 0.
export function changesUrl(base = "", ticket: string | null = null, from = -1): string {
  return `${base}/v1/events/tail${query({ shown: "true", from_position: from, ticket })}`;
}

// How long the stream may be down and still open again just after the last event it heard, so each change it
// missed is told by name, as the live region needs (components/Announcer.tsx). A stream down longer opens from
// the newest event: the store reads everything shown when it opens, and a long backlog would only read it again.
export const RESUME_WITHIN_MS = 5 * 60_000;

const isKind = (kind: unknown): kind is Kind => (KINDS as readonly unknown[]).includes(kind);

// What one line of the stream says changed, and when, or null for a line that does not say.
export function changeOf(line: unknown): Change | null {
  const said = line as { changes?: unknown; task_id?: unknown; goal_id?: unknown; time_utc?: unknown; win?: unknown } | null;
  if (!said || !Array.isArray(said.changes)) return null;
  const at = typeof said.time_utc === "string" ? Date.parse(said.time_utc) : NaN;
  return {
    kinds: said.changes.filter(isKind),
    task: typeof said.task_id === "string" && said.task_id ? said.task_id : null,
    goal: typeof said.goal_id === "string" && said.goal_id ? said.goal_id : null,
    at: Number.isNaN(at) ? undefined : at,
    win: said.win === true || undefined,
  };
}

// How long before a stream that failed is opened again: at once the first time, since the usual cause is a
// ticket that ran out, then longer each time, up to half a minute.
export function reopenAfter(failures: number): number {
  return failures <= 1 ? 0 : Math.min(2000 * (failures - 1), 30_000);
}

// Opens the stream and keeps it open. A stream that fails is closed and opened again with a new ticket: the
// browser would open it again with the old one, which lasts minutes, while the edge ends a stream after an hour.
// It opens again just after the last event it heard, within RESUME_WITHIN_MS of failing, so what changed meanwhile
// is told as it happened. The store is told when it opens and when it ends, so it reads everything shown once at
// each opening and on a pace while it is down.
function follow(): () => void {
  let live = true;
  let stream: EventSource | null = null;
  let retry: ReturnType<typeof setTimeout> | undefined;
  let settle: ReturnType<typeof setTimeout> | undefined;
  let batch: Change[] = [];
  let failures = 0;
  // The position of the last event heard, and when the stream last failed after it opened.
  let last: number | null = null;
  let downSince = 0;
  const reopen = (err?: unknown) => {
    if (failures === 0) downSince = Date.now();
    streamIs(false);
    // Stop reconnecting when the edge refuses access (403), such as after deprovisioning.
    if (forbidden(err)) return;
    if (live) retry = setTimeout(open, reopenAfter(++failures));
  };
  const open = () =>
    api.ticket("stream").then(
      ({ base, ticket }) => {
        if (!live) return;
        if (last !== null && Date.now() - downSince > RESUME_WITHIN_MS) last = null;
        stream = new EventSource(changesUrl(base, ticket, last ?? -1));
        stream.onopen = () => {
          failures = 0;
          streamIs(true);
        };
        stream.addEventListener("event", (message) => {
          let line: { position?: unknown } | null = null;
          let change: Change | null = null;
          try {
            line = JSON.parse((message as MessageEvent).data ?? "null");
            change = changeOf(line);
          } catch {
            // A line that cannot be read says nothing.
          }
          // An event service that does not say what changed is no stream of changes: the store keeps its pace.
          if (!change) return streamIs(false);
          // The service may send a row that committed late, below one it sent: the stream goes on from the highest.
          if (typeof line?.position === "number") last = Math.max(last ?? 0, line.position);
          batch.push(change);
          settle ??= setTimeout(() => {
            settle = undefined;
            const told = batch;
            batch = [];
            if (!live) return;
            void changed(told);
            if (told.some((one) => one.win)) won();
          }, SETTLE_MS);
        });
        stream.onerror = () => {
          stream?.close();
          reopen();
        };
      },
      reopen,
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
