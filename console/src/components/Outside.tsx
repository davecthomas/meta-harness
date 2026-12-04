import { useSyncExternalStore } from "react";
import { Alert, Anchor, Stack, Text } from "@mantine/core";
import { IconCloudOff } from "@tabler/icons-react";
import { api, goalStatus, type Goal, type OutsideSystem } from "../api";
import { say } from "../said";
import { when } from "./ui";

// A system outside Muxxy that is down (GitHub Actions, a model provider): one notice over every page, and one
// calm state for whatever waits on it. The scheduler's kill switch has the same shape (KillSwitch.tsx): one
// reading, shared, read again on a timer, and kept when a read fails.
//
// What waits on an outside system is decided by the services and served: a task's standing names the owner
// "outside" and the system, a goal's standing names the system, a repo's health names what held its base. Every
// page asks heldBy for that and draws WaitsOnOutside. No page works it out from a status or a reason's text.

export const OUTSIDE_POLL_MS = 30_000;

// One reading shared by the notice and every page that names a system.
let current: { down: OutsideSystem[]; readAt: number | null } = { down: [], readAt: null };
const listeners = new Set<() => void>();
let timer: ReturnType<typeof setInterval> | undefined;

function publish(next: typeof current) {
  current = next;
  listeners.forEach((listener) => listener());
}

// Reads which systems are down now. A read that fails keeps the last reading: with none yet, nothing is down.
export function readOutside(): Promise<void> {
  return api.outside().then(
    (found) => publish({ down: Array.isArray(found?.down) ? found.down.filter((d) => typeof d?.id === "string") : [], readAt: Date.now() }),
    () => undefined,
  );
}

// Forgets the reading: between tests, which each start with their own.
export function forgetOutside(): void {
  current = { down: [], readAt: null };
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  if (listeners.size === 1) {
    void readOutside();
    timer = setInterval(() => void readOutside(), OUTSIDE_POLL_MS);
  }
  return () => {
    listeners.delete(listener);
    if (!listeners.size) {
      clearInterval(timer);
      timer = undefined;
    }
  };
}

// The systems that are down now, for a component.
export function useOutside(): OutsideSystem[] {
  return useSyncExternalStore(subscribe, () => current).down;
}

// A held thing whose system the services did not name.
const UNNAMED = "outside";

type Standing = { owner?: string; system?: string | null; outside?: string | null };
type Holdable = { standing?: Standing | null; held_by?: string | null; held_by_system?: string | null };

// The outside system a task, a goal, a repo or a goal's issue waits on, by its id; null when it waits on none. A
// goal's issue holds the planner's answer (held_by_system, planner/board.py); one asked about with the goal's
// tasks waits when its task does. This reads the served fields and nothing else.
export function heldBy(thing: Holdable | null | undefined): string | null;
export function heldBy(issue: { task_id: string | null } | null | undefined, tasks: Record<string, Holdable | undefined>): string | null;
export function heldBy(thing: (Holdable & { task_id?: string | null }) | null | undefined, tasks?: Record<string, Holdable | undefined>): string | null {
  if (!thing) return null;
  if (thing.held_by_system) return thing.held_by_system;
  if (tasks) return thing.task_id ? heldBy(tasks[thing.task_id]) : null;
  if (thing.held_by) return thing.held_by;
  const standing = thing.standing;
  if (!standing) return null;
  if (standing.outside) return standing.outside;
  return standing.owner === "outside" ? standing.system || UNNAMED : null;
}

// The status a goal's badge shows: one an outside system holds says that, whatever its own status.
export function goalBadge(goal: Pick<Goal, "status" | "started_at" | "standing" | "plan_only" | "plan_approved_at">): string {
  return heldBy(goal) ? "waits_outside" : goalStatus(goal);
}

// A system's name as a person knows it. One the reading does not hold is not named by its id.
export function systemName(system: string, down: OutsideSystem[]): string {
  return down.find((d) => d.id === system)?.name || "an outside service";
}

// What a held thing says, wherever it shows.
export function waitsWords(name: string): string {
  return `Waiting on ${name}. Nothing needed from you.`;
}

// The calm state of anything an outside system holds: in place of a failure, an ask or a button.
export function WaitsOnOutside({ system, size = "sm" }: { system: string; size?: "xs" | "sm" | "lg" }) {
  const down = useOutside();
  return (
    <Text size={size} c={size === "lg" ? undefined : "dimmed"} fw={size === "lg" ? 650 : undefined} data-testid="waits-on-outside">
      {waitsWords(systemName(system, down))}
    </Text>
  );
}

// How many things wait on a system, in words.
export function heldWords(held: number): string {
  return `${held} ${held === 1 ? "item waits" : "items wait"} on it.`;
}

// One line for a system that is down: what that means here, since when, and where its own status is.
export function noticeWords(system: OutsideSystem): string {
  return `${say(system.says)} Since ${when(system.since)}.${system.held > 0 ? ` ${heldWords(system.held)}` : ""}`;
}

// Over every page while an outside system is down: one calm line for each. Nothing while all are up.
export function OutsideNotice() {
  const down = useOutside();
  if (!down.length) return null;
  return (
    <Alert color="blue" variant="light" mb="md" icon={<IconCloudOff size={18} />} data-testid="outside-notice" role="status">
      <Stack gap={4}>
        {down.map((system) => (
          <Text key={system.id} size="sm" data-testid={`outside-${system.id}`}>
            {noticeWords(system)}
            {system.url && /^https?:/.test(system.url) && (
              <> <Anchor href={system.url} target="_blank" rel="noreferrer" size="sm">{system.name} status</Anchor></>
            )}
          </Text>
        ))}
      </Stack>
    </Alert>
  );
}
