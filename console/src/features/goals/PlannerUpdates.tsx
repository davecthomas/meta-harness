import { Details, Said } from "../../components/Said";
import { Failed } from "../../components/Failed";
import { useState } from "react";
import { useNow } from "../../clock";
import { Link } from "react-router-dom";
import type { Served } from "../../said";
import { Alert, Anchor, Badge, Button, Collapse, Group, Loader, Paper, Stack, Text, Timeline } from "@mantine/core";
import { IconRefresh } from "@tabler/icons-react";
import { VoiceMark } from "../../components/Voice";
import { api, type GoalStanding } from "../../api";
import { buttonLabel, described } from "../../commands";
import { GOAL } from "./goalCommands";
import { SubTitle, when } from "../../components/ui";
import { NeedButton, type Need } from "./needActions";
import { ownerOf } from "./needOwners";
import { useWaitingNeeds } from "../overview/needsYou";
import { WaitsOnOutside } from "../../components/Outside";
import { AiTyping } from "../../components/AiWriting";
import { useData } from "../../data";
import { useAction } from "../../action";

// The need's shape, its actions and the events a need's button sends live with the buttons (needActions.tsx).
// They are named here too, for the pages that have always read them from the planner's panel.
export { APPROVE_PLAN, OPEN_SETTINGS, REPLAN, SHOW_ISSUES } from "./needActions";
export type { Need, NeedAction } from "./needActions";

// One update the planner wrote for the goal: where it stands, what changed, what needs the operator and what
// happens next.
export interface PlannerUpdate {
  number: number;
  headline: string;
  body: string;
  needs_you: Need[];
  next: string;
  created_at: string;
  // The plan version it was written about; absent on an update from before versions were kept.
  plan_version?: number | null;
}

export interface PlannerUpdatesRead {
  updates?: PlannerUpdate[];
  enabled?: boolean;
  // Why the latest update could not be written, when it could not.
  error?: string | null;
  // The goal has moved since the latest update was written (a plan approved, a task merged, a goal canceled).
  // Its words are then about a goal that is gone: they are not shown as how things stand. The planner is
  // writing the new one, which arrives by itself.
  stale?: boolean;
  // Where a planning goal's plan stands now: its version, and whether the planner is writing a new one.
  plan?: { version: number | null; replanning: boolean } | null;
  // What the goal needs now, from the one list every page reads (planner/needs.py). The panel's rows and
  // buttons are these, so they say what the Overview and the inbox say. Absent from an older planner.
  needs?: Need[];
  // The goal has had every update the configuration allows, so no more is written for it.
  capped?: boolean;
  // The goal is paused and the latest update is from before the pause.
  paused?: boolean;
  // The panel's own sentences about its updates, by name (said.py UPDATES): first, moved, acted, replaced,
  // replanning and capped.
  says?: Record<string, Served>;
}

// How long ago, in the words a person would use.
export function since(iso: string, now = Date.now()): string {
  const minutes = Math.max(0, Math.round((now - Date.parse(iso)) / 60_000));
  if (minutes < 1) return "just now";
  if (minutes < 60) return minutes === 1 ? "1 minute ago" : `${minutes} minutes ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return hours === 1 ? "1 hour ago" : `${hours} hours ago`;
  return when(iso);
}

// The actions that are about the plan itself.
const PLAN_ACTIONS: string[] = ["approve_plan", "fix_plan", "answer_plan", "accept_fix"];

// The most reasons a fix shows before it counts the rest: a person deciding reads a few, never a page.
export const FIX_REASONS_SHOWN = 5;

// What a fix to the plan is, for someone deciding whether to accept it: why it was drafted (each gap with what
// settles it), then its changes as a count for each kind. Never a line for each task it touches.
export function FixFacts({ need }: { need: Pick<Need, "fixes" | "changes"> }) {
  const fixes = need.fixes ?? [];
  const changes = need.changes ?? [];
  if (!fixes.length && !changes.length) return null;
  const shown = fixes.slice(0, FIX_REASONS_SHOWN);
  return (
    <Stack gap={6} data-testid="planner-fix-facts">
      {shown.map((fix, i) => (
        <Text key={i} size="sm" data-testid="planner-fix-reason">
          <Text span fw={600}>{fix.change}</Text>{" "}
          <Text span c="dimmed">{fix.gap}</Text>
        </Text>
      ))}
      {fixes.length > shown.length && <Text size="sm" c="dimmed">and {fixes.length - shown.length} more</Text>}
      {changes.length > 0 && (
        <Group gap={6} data-testid="planner-fix-counts">
          {changes.map((line) => <Badge key={line} variant="default" tt="none" radius="sm">{line}</Badge>)}
        </Group>
      )}
    </Stack>
  );
}

// What an update asks of the operator, each with the button that resolves it.
function NeedsYou({ needs, planning, goalId, label, onDone }: { needs: Need[]; planning: boolean; goalId: string; label: string | null; onDone: () => void }) {
  if (!needs.length) return null;
  return (
    <Alert color="yellow" variant="light" p="sm" title={needs.length === 1 ? "Needs you" : `Needs you: ${needs.length} things`} data-testid="planner-needs-you">
      <Stack gap="xs">
        {needs.map((need, i) => (
          <Group key={i} justify="space-between" wrap="wrap" gap="sm" data-testid="planner-need">
            <Stack gap={2} style={{ flex: "1 1 240px" }}>
              <Text size="sm">{need.what}</Text>
              {need.action === "accept_fix" && <FixFacts need={need} />}
            </Stack>
            <NeedButton need={need} planning={planning} goalId={goalId} label={label} onDone={onDone} />
          </Group>
        ))}
      </Stack>
    </Alert>
  );
}

// What asked for an update now, to the action that asks (useAction `by`): the panel's button, or an action taken
// from the panel, after which the panel says the update is on its way where the need was.
const ASK = "ask";
const NEED = "need";

// The planner keeping the operator up to date, at the head of the goal's page: its latest update in plain
// language (where the goal stands, what changed, what needs the operator, what happens next), the ones before
// it, and a way to ask for one now. open: the goal is not closed, so its updates are reread as it moves. changes:
// the viewer may change the goal (moves.ts), so they may ask for an update, which their keys pay for, and the new one
// they start is awaited.
// Nothing is shown when updates are off, or for a goal that never had one and will not get one.
// standing: where the goal stands, whose named need the line at the top of the goal's page draws (needOwners.ts).
export function PlannerUpdates({ goalId, open, changes, planning = false, label = null, standing: where = null }: { goalId: string; open: boolean; changes: boolean; planning?: boolean; label?: string | null; standing?: GoalStanding | null }) {
  const read: PlannerUpdatesRead | null = useData(api.goalUpdates(goalId)).data;
  const [earlier, setEarlier] = useState(false);
  // The store reads the updates again when the goal changes, a new update included (goal_update_written). The
  // clock keeps the latest's age true in between.
  const now = useNow(open, 60_000);

  // Asks for an update now: from Ask for an update, or after an action taken from the panel (NEED).
  const { busy, by, failed, act } = useAction();
  const ask = (control: string) => act((run) => run(described(GOAL.ask_update, { goal: goalId })), control);
  const asking = busy && by === ASK;
  // An action taken from the panel: the need it answered is hidden at once, and a new update is asked for.
  const acted = busy && by === NEED;
  const done = () => ask(NEED);

  const updates = read?.updates ?? [];
  const waitsOn = useWaitingNeeds();
  if (!read || read.enabled === false || !Array.isArray(read.updates)) return null;
  if (!updates.length && !open) return null;
  const [latest, ...before] = updates;
  // The goal moved since the latest update: its words are held back until the new one arrives.
  const moved = open && changes && read.stale === true && !read.capped;
  // The panel's sentences about its own updates are the server's (said.py UPDATES).
  const says = read.says ?? {};
  // An update is about the plan as it was when written. Once the plan is another version, what the update asks
  // is about a plan that is gone: it asks nothing, and says the next update is on its way. While the planner
  // writes a new version, nothing about the plan is the operator's either.
  const standing = planning ? read.plan : null;
  const replaced =
    standing?.version != null && latest?.plan_version != null && standing.version !== latest.plan_version
      ? { now: standing.version, then: latest.plan_version }
      : null;
  const ofPlan = (need: Need) => PLAN_ACTIONS.includes(need.action || (need.ref ? "open_issue" : "approve_plan"));
  // What needs the operator is the planner's one list, read as the panel is: the update's own rows are what
  // its model wrote when it was written, kept for a planner that does not serve the list. A need another part of
  // the goal's page draws is drawn there, once (needOwners.ts).
  const listed = read.needs ?? latest?.needs_you ?? [];
  const asked = listed.filter((need) => ownerOf(need, where) === "planner");
  // What an outside system holds asks nothing until it is back: said once, calmly, with no button.
  const waiting = asked.map((need) => waitsOn(need, goalId)).filter((system): system is string => !!system);
  const needs = (standing?.replanning ? asked.filter((need) => !ofPlan(need)) : asked).filter((need) => !waitsOn(need, goalId));
  // What the update's model noted for the operator that the list does not hold: a plan's gaps to weigh
  // before approving. Said as text under the rows, with no button of its own.
  const held = new Set([...needs, ...listed].map((need) => need.what));
  const notes = read.needs ? (latest?.needs_you ?? []).map((need) => need.what).filter((what) => what && !held.has(what)) : [];

  return (
    <Paper withBorder p="lg" mb="md" radius="md" data-testid="planner-updates" style={{ borderLeft: "5px solid var(--mantine-color-indigo-6)" }}>
      <Group justify="space-between" align="flex-start" wrap="nowrap" mb={latest ? "xs" : 0}>
        <Group gap="sm" wrap="nowrap" align="flex-start">
          <VoiceMark who="planner" size={38} />
          <Stack gap={2}>
            <Text size="xs" tt="uppercase" fw={700} c="indigo" style={{ letterSpacing: 0.4 }}>
              Goal Planner{latest ? ` · ${since(latest.created_at, now)}` : ""}
            </Text>
            {latest && moved ? (
              <Stack gap={4} data-testid="planner-moved">
                <Text size="xl" fw={650} lh={1.3} data-testid="planner-headline"><Said served={says.moved} inline /></Text>
                <AiTyping />
              </Stack>
            ) : latest ? (
              <>
                {read.paused && <Text size="sm" c="dimmed" data-testid="planner-paused"><Said served={says.paused} inline /></Text>}
                {/* The goal is over. This update was written while it ran, so the page says that first and sets its
                    headline smaller: "Seven tasks running" led a met goal's page as if it were now. */}
                {!open && (
                  <Text size="sm" fw={600} data-testid="planner-goal-over">
                    This is the last update from before the goal ended. Nothing here needs you now.
                  </Text>
                )}
                <Text size={open ? "xl" : "md"} fw={open ? 650 : 500} c={open ? undefined : "dimmed"} lh={1.3} data-testid="planner-headline">{latest.headline}</Text>
              </>
            ) : (
              <Text size="sm"><Said served={says.first} inline /></Text>
            )}
          </Stack>
        </Group>
        {open && changes && (
          <Button size="xs" variant="default" style={{ flexShrink: 0 }} leftSection={<IconRefresh size={14} />} loading={asking} disabled={acted} onClick={() => void ask(ASK)}>
            {buttonLabel(GOAL.ask_update)}
          </Button>
        )}
      </Group>
      {latest && moved && (
        // What needs the operator is read from the records as the page is, so it stays true while the words wait.
        <Stack gap="sm" pl={50}>
          <NeedsYou needs={needs} planning={planning} goalId={goalId} label={label} onDone={() => void done()} />{waiting.length > 0 && <WaitsOnOutside system={waiting[0]} />}
        </Stack>
      )}
      {latest && !moved && (
        <Stack gap="sm" pl={50}>
          <Text size="md" c={open ? undefined : "dimmed"} style={{ whiteSpace: "pre-wrap" }}>{latest.body}</Text>
          {acted ? (
            // What was asked is done, so it is no longer asked: the update that says so takes a model call, and
            // until it arrives the panel says what is happening, where the button was.
            <Group gap="xs" data-testid="planner-acted" role="status">
              <Loader size="xs" />
              <Text size="sm"><Said served={says.acted} inline /></Text>
            </Group>
          ) : open && changes && read.capped && read.stale ? (
            // Every update the configuration allows is written: say so, with where to raise it, and still ask.
            <>
              <Group gap="xs" data-testid="planner-capped" role="status">
                <Text size="sm"><Said served={says.capped} inline /></Text>
                <Anchor component={Link} to="/config?kind=planning" size="sm">Open the planning configuration</Anchor>
              </Group>
              <NeedsYou needs={needs} planning={planning} goalId={goalId} label={label} onDone={() => void done()} />{waiting.length > 0 && <WaitsOnOutside system={waiting[0]} />}
            </>
          ) : open && replaced ? (
            <Group gap="xs" data-testid="planner-plan-replaced" role="status">
              <Loader size="xs" />
              <Text size="sm"><Said served={says.replaced} inline /></Text>
            </Group>
          ) : open ? (
            <>
              {/* Notes written before a pause ask about work that has stopped. */}
              {!replaced && !read.paused && notes.length > 0 && (
                <Stack gap={2} data-testid="planner-notes">
                  <SubTitle>Notes from the planner</SubTitle>
                  {notes.map((note) => <Text key={note} size="sm">{note}</Text>)}
                </Stack>
              )}
              {needs.length < asked.length && (
                <Group gap="xs" data-testid="planner-replanning" role="status">
                  <Loader size="xs" />
                  <Text size="sm"><Said served={says.replanning} inline /></Text>
                </Group>
              )}
              <NeedsYou needs={needs} planning={planning} goalId={goalId} label={label} onDone={() => void done()} />{waiting.length > 0 && <WaitsOnOutside system={waiting[0]} />}
            </>
          ) : null /* The goal is over: what the update asked for then is asked of nobody now, so it has no button. */}
          {open && !replaced && latest.next && (
            <Text size="sm"><Text span fw={650}>Next: </Text>{latest.next}</Text>
          )}
        </Stack>
      )}
      {failed && <Alert color="red" variant="light" mt="sm" p="xs" data-testid="planner-update-refused"><Failed failure={failed} /></Alert>}
      {read.error && !failed && (
        <Text size="sm" c="dimmed" mt="sm" pl={50} component="div">
          The planner could not write its latest update. It tries again every minute. Press Ask for an update to try now.
          <Details>{read.error}</Details>
        </Text>
      )}
      {before.length > 0 && (
        <Stack gap="xs" mt="sm" pl={50}>
          <Anchor component="button" type="button" size="sm" style={{ alignSelf: "flex-start" }} onClick={() => setEarlier((v) => !v)} aria-expanded={earlier}>
            {earlier ? "Hide earlier updates" : before.length === 1 ? "1 earlier update" : `${before.length} earlier updates`}
          </Anchor>
          <Collapse expanded={earlier}>
            <Timeline bulletSize={12} lineWidth={2} color="indigo">
              {before.map((update) => (
                <Timeline.Item key={update.number} title={<Text size="sm" fw={600}>{update.headline}</Text>}>
                  <Text size="sm" style={{ whiteSpace: "pre-wrap" }}>{update.body}</Text>
                  <Text size="xs" c="dimmed">{when(update.created_at)}</Text>
                </Timeline.Item>
              ))}
            </Timeline>
          </Collapse>
        </Stack>
      )}
    </Paper>
  );
}
