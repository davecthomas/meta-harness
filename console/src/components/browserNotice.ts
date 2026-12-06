// Created by the meta-harness in run t-a867184d70dc:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import type { MhEvent } from "../api";

// Browser notifications for the open tab: when one may show, how a click opens what it is about, and which
// goal_met events are new.

export function mayNotify(on: boolean): boolean {
  return on && typeof Notification !== "undefined" && Notification.permission === "granted";
}

// Shows a notification. Clicking it focuses this tab and opens `open` (an in-app path or an outside address).
export function showNotice(body: string, tag: string, open: (to: string) => void, to: string): void {
  const n = new Notification("Muxxy", { body, tag });
  n.onclick = () => {
    window.focus();
    open(to);
    n.close();
  };
}

// The goal ids of goal_met events not in `seen`, which it then adds them to. The first call (seen null)
// only records what is there, so a goal met before the page opened is never told of.
export function newlyMet(events: MhEvent[], seen: Set<string> | null): { seen: Set<string>; fresh: string[] } {
  const ids = events.filter((e) => e.event_type === "goal_met" && typeof e.payload?.goal_id === "string").map((e) => e.payload.goal_id as string);
  const next = new Set([...(seen ?? []), ...ids]);
  return { seen: next, fresh: seen ? [...new Set(ids)].filter((id) => !seen.has(id)) : [] };
}
