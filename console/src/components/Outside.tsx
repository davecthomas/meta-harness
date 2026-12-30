import { useMemo } from "react";
import { Alert, Anchor, Stack, Text } from "@mantine/core";
import { IconCloudOff } from "@tabler/icons-react";
import { api, goalStatus, type Goal, type OutsideSystem } from "../api";
import { forget as forgetData, readNow, useData } from "../data";
import { say } from "../said";
import { dateTimeWithZone } from "../display";

// A system outside Muxxy that is down (GitHub Actions, a model provider): one notice over every page, and one
// calm state for whatever waits on it. The scheduler's kill switch has the same shape (KillSwitch.tsx): one
// reading, shared, and kept when a read fails.
//
// What waits on an outside system is decided by the services and served: a task's standing names the owner
// "outside" and the system, a goal's standing names the system, a repo's health names what held its base. Every
// page asks heldBy for that and draws WaitsOnOutside. No page works it out from a status or a reason's text.

// One reading shared by the notice and every page that names a system (data.ts): read again when the stream says
// an outside system changed, and kept when a read fails. With none yet, nothing is down.
const NONE: OutsideSystem[] = [];

// Reads which systems are down now, for every page showing them.
export function readOutside(): Promise<void> {
  return readNow(api.outside());
}

// Forgets the reading: between tests, which each start with their own.
export const forgetOutside = forgetData;

// The systems that are down now, for a component.
export function useOutside(): OutsideSystem[] {
  return useData(api.outside()).data?.down ?? NONE;
}

// Every system something may wait on now, to name it: those that are down, then those that have trouble, which hold
// only what is itself stuck.
export function useHolding(): OutsideSystem[] {
  const found = useData(api.outside()).data;
  return useMemo(() => (found ? [...found.down, ...found.trouble] : NONE), [found]);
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

// The status a goal's badge shows: one an outside system holds says that, whatever its own status, and a planning
// goal whose plan waits for its owner says that, as the line at the top of its page does (planner/goal_standing.py).
export function goalBadge(goal: Pick<Goal, "status" | "started_at" | "standing" | "ending">): string {
  if (heldBy(goal)) return "waits_outside";
  if (goal.status === "planning" && goal.standing?.state === "needs_you" && goal.standing.stage === "plan") return "plan_waits";
  return goalStatus(goal);
}

// A system's name as a person knows it. One the reading does not hold is not named by its id.
export function systemName(system: string, holding: OutsideSystem[]): string {
  return holding.find((d) => d.id === system)?.name || "an outside service";
}

// What a held thing says, wherever it shows.
export function waitsWords(name: string): string {
  return `Waiting on ${name}. Nothing needed from you.`;
}

// The calm state of anything an outside system holds: in place of a failure, an ask or a button.
export function WaitsOnOutside({ system, size = "sm" }: { system: string; size?: "xs" | "sm" | "lg" }) {
  const holding = useHolding();
  return (
    <Text size={size} c={size === "lg" ? undefined : "dimmed"} fw={size === "lg" ? 650 : undefined} data-testid="waits-on-outside">
      {waitsWords(systemName(system, holding))}
    </Text>
  );
}

// How many things wait on a system, in words.
export function heldWords(held: number): string {
  return `${held} ${held === 1 ? "item waits" : "items wait"} on it.`;
}

// One line for a system that is down: what that means here, since when, and where its own status is.
export function noticeWords(system: OutsideSystem): string {
  return `${say(system.says)} Since ${dateTimeWithZone(system.since)}.${system.held > 0 ? ` ${heldWords(system.held)}` : ""}`;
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
