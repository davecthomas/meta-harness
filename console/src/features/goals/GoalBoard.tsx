import { sayInline } from "../../said";
import { useEffect, useState, type ReactNode } from "react";
import { WaitLine } from "../tasks/WaitLine";
import { Anchor, Badge, Group, Paper, Progress, SimpleGrid, Stack, Text, Tooltip } from "@mantine/core";
import { Link, useNavigate } from "react-router-dom";
import { issueUrl, type Goal, type IssueProgress, type MhEvent, type Task } from "../../api";
import { budgetColor, budgetStanding, budgetWords } from "./budget";
import { PrLink, StatusBadge } from "../../components/ui";
import { BOX_BORDER_WIDTH, useBoxBorder, type BoxColor } from "../../components/boxBorder";
import { projection } from "../tasks/Spend";
import { NowLine } from "../tasks/TaskPath";
import { moneyText } from "../../money";
import { SizeBadge, SizingDoubts, SplitWindows, gapText } from "./sizing";
import { SummarySource } from "./SummarySource";
import { FixIssue, withSizing } from "./FixIssue";
import type { SizingRecord } from "./api";
import { SplitNote } from "./SplitNote";
import { NeedButton } from "./needActions";
import type { ServerNeed } from "../overview/needsYou";
import { finished, originals, replaced, splitColumn } from "./splits";
import { heldBy, systemName, useOutside, waitsWords, WaitsOnOutside } from "../../components/Outside";

// The board's columns, in order, each with its color in the board and the graph.
export const COLUMNS = [
  { key: "queued", label: "Queued", color: "gray" },
  { key: "running", label: "Running", color: "blue" },
  { key: "review", label: "In review", color: "violet" },
  { key: "done", label: "Done", color: "teal" },
  { key: "attention", label: "Needs attention", color: "red" },
  // Hidden while empty: a task that failed or was canceled, which nobody is asked about.
  { key: "stopped", label: "Stopped", color: "gray" },
] as const;
export type Column = (typeof COLUMNS)[number]["key"];

const STOPPED = new Set(["failed", "review_unresolved", "canceled"]);

// What the goal's needs (GET /v1/needs, through needsYou.ts) ask about an issue: by its ref, or its task's id.
// The Board decides nothing about who is needed; it draws what the list says.
export type NeedOf = (issue: IssueProgress) => ServerNeed | undefined;
export const NO_NEEDS: NeedOf = () => undefined;
export function needOf(needs: readonly ServerNeed[]): NeedOf {
  return (issue) => needs.find((n) => n.ref === issue.ref || (!!issue.task_id && n.task_id === issue.task_id));
}

// The outside system an issue waits on, when its task's standing names one (components/Outside.tsx).
export type HeldOf = (issue: IssueProgress) => string | null;
export const NOT_HELD: HeldOf = () => null;

// Which column an issue is in. all holds every issue of the goal: one a split made may be listed elsewhere on
// the page. need: what the list of needs asks about an issue; an issue is in Needs attention only when it asks.
// held: the outside system an issue waits on. Such an issue has not stopped, however its task last ended: it
// stays where its work is.
export function columnOf(issue: IssueProgress, _byRef: Map<string, IssueProgress>, _seen = new Set<string>(), all = _byRef, need: NeedOf = NO_NEEDS, held: HeldOf = NOT_HELD): Column {
  const status = issue.task_status;
  if (need(issue)) return "attention";
  // The issues it was split into run in its place.
  if (issue.state !== "closed" && issue.pr_state !== "merged" && replaced(issue)) return splitColumn(issue, all);
  if (finished(issue)) return "done";
  if (!held(issue) && ((status && STOPPED.has(status)) || issue.refused_reason)) return "stopped";
  if (issue.pr_url && issue.pr_state !== "closed" && issue.pr_state !== "merged") return "review";
  if (status === "running" || status === "taken_over") return "running";
  return "queued";
}

// Each issue's column, and how far right the graph draws it: past every issue it waits on and every issue it
// was split from. 0 for an issue with none of either among those shown.
export function layout(issues: IssueProgress[], every = issues, need: NeedOf = NO_NEEDS, held: HeldOf = NOT_HELD): { column: Map<string, Column>; depth: Map<string, number> } {
  const byRef = new Map(issues.map((i) => [i.ref, i]));
  const all = new Map(every.map((i) => [i.ref, i]));
  const column = new Map(issues.map((i) => [i.ref, columnOf(i, byRef, new Set(), all, need, held)]));
  const from = originals(issues);
  const depth = new Map<string, number>();
  const visit = (ref: string, path: Set<string>): number => {
    if (depth.has(ref)) return depth.get(ref)!;
    if (path.has(ref)) return 0; // A cycle: the planner refuses those, so stop rather than loop.
    path.add(ref);
    const deps = [...(byRef.get(ref)?.depends_on ?? []), ...(from.get(ref) ?? [])].filter((d) => byRef.has(d));
    const d = deps.length ? 1 + Math.max(...deps.map((dep) => visit(dep, path))) : 0;
    path.delete(ref);
    depth.set(ref, d);
    return d;
  };
  issues.forEach((i) => visit(i.ref, new Set()));
  return { column, depth };
}

function shortRef(ref: string): string {
  return ref.replace(/^[a-z]+:/, "");
}

// events: the steps the issue's task has recorded, for what it is doing now.
// fix: Fix with AI on a card the sizing marks, for the goal named; onFixed gets the sizing an accept recorded.
function IssueCard(props: {
  issue: IssueProgress;
  task?: Task;
  usd?: number;
  actions?: ReactNode;
  events?: MhEvent[];
  // The issues it was split from.
  from?: string[];
  fix?: { goalId: string; onFixed: (sizing: SizingRecord | null) => void };
  // Where it stands, in words (standing); said only when it adds to the status badge.
  said?: string;
  // What the list of needs asks about it, with its button.
  need?: ServerNeed;
  onNeedDone?: () => void;
  // The outside system it waits on, when one holds its task: said calmly, in place of a failure or a button.
  system?: string | null;
}) {
  const { issue, task } = props;
  const url = issueUrl(issue.ref);
  const to = issue.task_id ? `/tasks/${issue.task_id}` : null;
  const checks = issue.checks?.state;
  const split = Boolean(issue.was_split);
  const held = issue.held_reason && !issue.task_id && !split && issue.state !== "closed" ? issue.held_reason : null;
  // A gap a held issue's reason already names is not said twice. A split issue's gaps hold nothing.
  const gap = held || split || issue.state === "closed" ? null : gapText(issue.missing);
  const colors = useBoxBorder();
  const [hovered, setHovered] = useState(false);
  return (
    <Paper
      withBorder
      p="xs"
      radius="sm"
      onMouseEnter={to ? () => setHovered(true) : undefined}
      onMouseLeave={to ? () => setHovered(false) : undefined}
      // Its title is a link to the task whose click area covers the card, below its controls (styles.css): a
      // click anywhere but a control opens the task, and so do Cmd-click and middle-click, in a new tab.
      className={to ? "mh-card-link" : undefined}
      data-testid="issue-card"
      // The border the timeline and the graph use. A card that opens its task has the strong one under the pointer.
      style={{
        borderStyle: "solid",
        borderWidth: BOX_BORDER_WIDTH,
        borderColor: hovered ? colors.strong : colors.neutral,
      }}
    >
      <Stack gap={4}>
        <Text size="sm" fw={500} lineClamp={2} title={task?.title ?? issue.title ?? undefined}>
          {to ? (
            <Anchor component={Link} to={to} className="mh-card-link-target" c="inherit" underline="never" aria-label={`Open task ${task?.title ?? issue.title ?? issue.ref}`}>
              {task?.name || task?.title || issue.title || shortRef(issue.ref)}
            </Anchor>
          ) : (
            task?.name || task?.title || issue.title || shortRef(issue.ref)
          )}
        </Text>
        <Group gap={6}>
          {url ? <Anchor href={url} target="_blank" size="xs" ff="monospace">{shortRef(issue.ref)}</Anchor> : <Text size="xs" ff="monospace">{issue.ref}</Text>}
        </Group>
        <Group gap={6}>
          {issue.task_status && <StatusBadge status={props.system ? "waits_outside" : issue.task_status} />}
          <SizeBadge issue={issue} />
          {props.usd !== undefined && props.usd > 0 && <Text size="xs" c="dimmed">${props.usd.toFixed(2)}</Text>}
        </Group>
        {/* Why a task that has not started waits: which tasks are changing the same files, or what else. */}
        {task && <WaitLine task={task} />}
        {/* What a running task is doing now, and for how long: "Working" alone does not say. */}
        {issue.task_status === "running" && props.events && <NowLine events={props.events} compact />}
        {issue.pr_url && (
          <Group gap={6}>
            <PrLink url={issue.pr_url} size="xs" />
            {checks && props.system ? (
              <Badge size="xs" variant="light" color="gray">checks waiting</Badge>
            ) : checks && (
              <Tooltip label={issue.checks?.failed.length ? `Failing: ${issue.checks.failed.join(", ")}` : `Checks ${checks}`}>
                <Badge size="xs" variant="light" color={checks === "passed" ? "teal" : checks === "failed" ? "red" : "yellow"}>checks {checks}</Badge>
              </Tooltip>
            )}
            <SummarySource issue={issue} />
          </Group>
        )}
        {props.system ? (
          <WaitsOnOutside system={props.system} size="xs" />
        ) : props.need ? (
          <Stack gap={4} data-testid="card-need">
            <Text size="xs" c="red" fw={600}>{props.said}</Text>
            <NeedButton need={props.need} planning={false} goalId={props.need.goal_id} label={props.need.label} onDone={props.onNeedDone ?? (() => undefined)} />
          </Stack>
        ) : props.said && /^(Checks failed|Waits on .* needs you)/.test(props.said) ? (
          <Text size="xs" data-testid="card-standing">{props.said}</Text>
        ) : null}
        {issue.refused_reason && <Text size="xs" c="red">{issue.refused_reason}</Text>}
        <SplitNote issue={issue} from={props.from} />
        {held && issue.size === "large" ? (
          // Too large for one task: said in parts, since the reason as one sentence is a wall of text.
          <Stack gap={4} data-testid="held-reason">
            <Text size="xs" fw={600} c="orange">Not started: too large for one task</Text>
            {(issue.size_reasons ?? []).length > 0 && (
              <Text size="xs" component="div">
                Why:
                <ul style={{ margin: "2px 0 0", paddingLeft: 16 }}>{issue.size_reasons!.map((r) => <li key={r}>{r}</li>)}</ul>
              </Text>
            )}
            {(issue.split ?? []).length > 0 && (
              <Text size="xs" component="div">
                Suggested split:
                <ol style={{ margin: "2px 0 0", paddingLeft: 16 }}>{issue.split!.map((s) => <li key={s}>{s}</li>)}</ol>
              </Text>
            )}
            <Text size="xs">
              {(issue.split ?? []).length > 0 ? "Split creates those as separate issues, and Muxxy works on them in place of this one. " : ""}Run anyway does it as one task. That makes a larger pull request, which is more likely to need fixes after review.
            </Text>
          </Stack>
        ) : held ? (
          <Text size="xs" c="orange" data-testid="held-reason">Not started: {held}</Text>
        ) : null}
        {gap && <Text size="xs" c="yellow.8" data-testid="issue-gap">{gap}</Text>}
        {!split && <SizingDoubts issue={issue} />}
        {props.fix && !split && <FixIssue goalId={props.fix.goalId} issue={issue} onAccepted={props.fix.onFixed} />}
        {props.actions}
        {/* Why a queued task has not started, from the scheduler. */}
        {task?.status === "queued" && task.held && <Text size="xs" lineClamp={3}>{moneyText(task.held.reason)}</Text>}
      </Stack>
    </Paper>
  );
}

// The goal's progress: its issues done of all, and what its tasks spent against its budget.
// goal: the goal, for how it stands against its budget: past it, the spend line says so and the bar changes color.
// A goal in one of these is over: nothing is left "to finish".
const ENDED = ["met", "canceled"];

export function GoalProgress(props: { issues: IssueProgress[]; all?: IssueProgress[]; spend: Record<string, number>; budget: string | null; onSpend?: () => void; goal?: Goal }) {
  const { column } = layout(props.issues, props.all);
  const done = props.issues.filter((i) => column.get(i.ref) === "done").length;
  const spent = Object.values(props.spend).reduce((a, b) => a + b, 0);
  const budget = props.budget ? Number(props.budget) : null;
  const projected = projection(spent, done, props.issues.length);
  const standing = props.goal ? budgetStanding(props.goal, spent) : "ok";
  const words = props.goal ? budgetWords(props.goal, spent) : null;
  return (
    <Group gap="xl" mb="md" data-testid="goal-progress">
      <Stack gap={2} w={220}>
        <Text size="xs" c="dimmed">{done} of {props.issues.length} issues done</Text>
        <Progress value={(100 * done) / props.issues.length} color="teal" />
      </Stack>
      <Stack gap={2} w={220}>
        <Text size="sm" c="dimmed">
          ${spent.toFixed(2)} spent{budget ? ` of $${budget.toFixed(2)}` : ""}{words && `: ${words}`}
          {projected !== null && done < props.issues.length && !ENDED.includes(props.goal?.status ?? "") && ` · about $${projected.toFixed(2)} to finish`}
          {props.onSpend && spent > 0 && (
            <>
              {" · "}
              <Anchor component="button" type="button" size="sm" onClick={props.onSpend}>see where it went</Anchor>
            </>
          )}
        </Text>
        {budget !== null && (
          <Progress value={Math.min(100, (100 * spent) / budget)} color={props.goal ? (standing !== "ok" ? budgetColor(standing) : spent >= 0.8 * budget ? "yellow" : "blue") : spent >= budget ? "red" : spent >= 0.8 * budget ? "yellow" : "blue"} />
        )}
      </Stack>
    </Group>
  );
}

// actions: what a card offers beyond opening its task, such as Run anyway and Split on an issue the planner held.
export function GoalBoard(props: {
  issues: IssueProgress[];
  // Every issue of the goal, for what was split into what; left out, the ones shown.
  all?: IssueProgress[];
  tasks: Record<string, Task>;
  spend: Record<string, number>;
  actions?: (issue: IssueProgress) => ReactNode;
  // Each running task's recorded steps, by task id, for the line that says what it is doing now.
  steps?: Record<string, MhEvent[]>;
  // The goal, for Fix with AI on each card its sizing marks; left out, the cards offer none.
  goalId?: string;
  // Called once Fix with AI changed an issue, to read the goal's issues again.
  onFixed?: () => void;
  // The goal's needs, from the one list (needsYou.ts): what puts an issue in Needs attention, with its button.
  needs?: readonly ServerNeed[];
  // Called once a need's button did its work.
  onNeedDone?: () => void;
}) {
  const need = needOf(props.needs ?? []);
  const held: HeldOf = (issue) => heldBy(issue, props.tasks);
  const { column } = layout(props.issues, props.all, need, held);
  const byRef = new Map(props.issues.map((i) => [i.ref, i]));
  const from = originals(props.all ?? props.issues);
  // The sizing an accepted fix recorded, by ref: shown on its card until the goal's issues are read again.
  const [fixed, setFixed] = useState<Record<string, SizingRecord>>({});
  useEffect(() => setFixed({}), [props.issues]);
  const goalId = props.goalId;
  return (
    // Split windows live above the columns: a card that changes column keeps its open window and drafts.
    <SplitWindows issues={props.all ?? props.issues}>
      <SimpleGrid cols={{ base: 1, sm: 3, lg: 5 }} spacing="sm" mb="lg">
        {COLUMNS.map((c) => {
          const cards = props.issues.filter((i) => column.get(i.ref) === c.key);
          if (c.key === "stopped" && !cards.length) return null;
          return (
            <Stack key={c.key} gap="xs" data-testid={`column-${c.key}`}>
              <Group gap={6}>
                <Badge color={c.color} variant="light">{c.label}</Badge>
                <Text size="xs" c="dimmed">{cards.length}</Text>
              </Group>
              {cards.map((i) => (
                <IssueCard
                  key={i.ref}
                  issue={fixed[i.ref] ? withSizing(i, fixed[i.ref]) : i}
                  task={i.task_id ? props.tasks[i.task_id] : undefined}
                  usd={i.task_id ? props.spend[i.task_id] : undefined}
                  events={i.task_id ? props.steps?.[i.task_id] : undefined}
                  actions={props.actions?.(i)}
                  from={from.get(i.ref)}
                  said={standing(i, column.get(i.ref)!, byRef, false, need, i.task_id ? props.tasks[i.task_id] : undefined)}
                  need={need(i)}
                  onNeedDone={props.onNeedDone}
                  system={held(i)}
                  fix={
                    goalId
                      ? {
                          goalId,
                          onFixed: (sizing) => {
                            if (sizing) setFixed((all) => ({ ...all, [i.ref]: sizing }));
                            props.onFixed?.();
                          },
                        }
                      : undefined
                  }
                />
              ))}
            </Stack>
          );
        })}
      </SimpleGrid>
    </SplitWindows>
  );
}

const NODE_W = 260;
const NODE_H = 58;
const GAP_X = 72;
const GAP_Y = 16;
// The graph uses color for two things only: work that is done, and work that needs the operator. Everything
// else is neutral and says its state in words, so the picture reads as an order of work and not as a palette.
// Every node's border has the one width the board and the timeline use.
const NODE_COLORS: Record<Column, BoxColor> = {
  queued: "neutral",
  running: "neutral",
  review: "neutral",
  done: "teal",
  attention: "red",
  stopped: "neutral",
};
// SVG centers a stroke on the rectangle's edge: the rectangle is drawn this far inside its node, so the
// whole border shows inside the node's box and no edge of the picture cuts it.
const INSET = BOX_BORDER_WIDTH / 2;

// How a split's arrow is dashed, in the graph and its legend.
const DASHES = "5 4";

// A short line drawn as the graph draws its arrows, for the legend.
function ArrowSample({ dashed = false }: { dashed?: boolean }) {
  return (
    <svg width={28} height={10} style={{ flexShrink: 0 }} aria-hidden="true">
      <line x1={0} y1={5} x2={28} y2={5} stroke="var(--mantine-color-dimmed)" strokeWidth={1.5} strokeDasharray={dashed ? DASHES : undefined} />
    </svg>
  );
}

// What Muxxy is doing about a task's failed checks, in its own words, when its status says.
function fixingChecks(task?: Task): string {
  const reason = task?.status_reason ?? "";
  return /^fixing its failed checks|rerun|reran/.test(reason) ? sayInline(reason) : "";
}

// A node's second line, and a card's: where the issue stands, and what it waits for.
// ended: the goal is over, so an issue that stopped is said as what it was left as. need: the list of needs.
// waits: what an issue an outside system holds says, in place of the rest.
export function standing(issue: IssueProgress, column: Column, byRef: Map<string, IssueProgress>, ended = false, need: NeedOf = NO_NEEDS, task?: Task, waits = ""): string {
  const parts = issue.split_into?.length;
  const asked = need(issue);
  if (asked) return `Needs you: ${asked.asks || asked.what}`;
  if (waits) return waits;
  if (replaced(issue)) return `Split${parts ? ` into ${parts}` : ""}: ${issue.state === "closed" ? "closed" : column === "done" && issue.pr_state !== "merged" ? "all done" : "open"}`;
  if (column === "done") return "Done";
  if (column === "stopped" || ended) {
    if (issue.task_status === "failed") return ended ? "Left failed" : "Failed";
    if (issue.task_status === "canceled") return "Canceled";
    if (issue.task_status === "review_unresolved") return ended ? "Left with its review unresolved" : "Review unresolved";
    if (issue.refused_reason) return "Not started, see why above";
    if (ended) return issue.task_id ? "Left unfinished" : "Never started";
  }
  // An issue it waits on that the list of needs asks about.
  const waitsOn = issue.depends_on.map((d) => byRef.get(d)).find((d) => d && need(d));
  if (waitsOn) return `Waits on ${shortRef(waitsOn.ref)}, which needs you`;
  if (issue.checks?.state === "failed" && (column === "running" || column === "review")) {
    const doing = fixingChecks(task);
    return doing ? `Checks failed. Muxxy is ${doing}` : "Checks failed";
  }
  if (column === "running") return "Running now";
  if (column === "review") return issue.pr_url ? `In review: pull request #${issue.pr_url.split("/").pop()}` : "In review";
  const open = issue.depends_on.filter((d) => byRef.has(d) && byRef.get(d)!.state !== "closed");
  return open.length ? `Waits on ${open.length} ${open.length === 1 ? "issue" : "issues"} to its left` : "Queued: waiting for its turn";
}

// The goal's issues in the order they can be worked, and what was split into what. An issue sits to the right
// of every issue it waits on, with a solid arrow from each, and of every issue it was split from, with a dashed
// one. An issue with several originals is drawn once. A goal with neither has nothing to draw, and says so.
export function GoalGraph(props: { issues: IssueProgress[]; all?: IssueProgress[]; tasks: Record<string, Task>; ended?: boolean; needs?: readonly ServerNeed[]; onNeedDone?: () => void }) {
  const navigate = useNavigate();
  const need = needOf(props.needs ?? []);
  const down = useOutside();
  const held: HeldOf = (issue) => heldBy(issue, props.tasks);
  const waitsOn = (issue: IssueProgress) => (held(issue) ? waitsWords(systemName(held(issue)!, down)) : "");
  const { column, depth } = layout(props.issues, props.all, need, held);
  const byRef = new Map(props.issues.map((i) => [i.ref, i]));
  const waits = props.issues.some((i) => i.depends_on.some((d) => byRef.has(d)));
  const splits = props.issues.some((i) => (i.split_into ?? []).some((part) => byRef.has(part)));
  const from = originals(props.all ?? props.issues);
  const colors = useBoxBorder();
  const [hovered, setHovered] = useState<string | null>(null);
  if (!waits && !splits) {
    return (
      <Paper withBorder p="md" mb="lg" data-testid="graph-no-order">
        <Text size="sm" fw={600}>No issue here waits on another or was split into others here</Text>
        <Text size="sm" c="dimmed">
          The graph draws which issue must finish before another can start, and what each split issue became.
          The Board shows where each issue stands. To make one wait on another, add a line "Depends on: #12" to
          its issue.
        </Text>
      </Paper>
    );
  }
  const levels: IssueProgress[][] = [];
  props.issues.forEach((i) => (levels[depth.get(i.ref)!] ??= []).push(i));
  const at = new Map<string, { x: number; y: number }>();
  levels.forEach((level, x) => level.forEach((i, y) => at.set(i.ref, { x: x * (NODE_W + GAP_X), y: y * (NODE_H + GAP_Y) })));
  const width = Math.max(levels.length, 1) * (NODE_W + GAP_X) - GAP_X;
  const height = Math.max(...levels.map((l) => l.length), 1) * (NODE_H + GAP_Y) - GAP_Y;
  return (
    <Stack gap="xs" mb="lg">
      <Group gap="lg" data-testid="graph-legend">
        {waits && (
          <Group gap={6} wrap="nowrap">
            <ArrowSample />
            <Text size="sm" c="dimmed">An arrow points from an issue to one that waits on it.</Text>
          </Group>
        )}
        {splits && (
          <Group gap={6} wrap="nowrap">
            <ArrowSample dashed />
            <Text size="sm" c="dimmed">A dashed arrow points from an issue to one it was split into.</Text>
          </Group>
        )}
        <Group gap={6}><Badge size="xs" color="red" variant="outline">red</Badge><Text size="xs" c="dimmed">needs attention: its button is below the graph</Text></Group>
        <Group gap={6}><Badge size="xs" color="teal" variant="outline">green</Badge><Text size="xs" c="dimmed">done</Text></Group>
      </Group>
      <div style={{ overflowX: "auto" }}>
        <svg width={width} height={height} role="img" aria-label="The goal's issues in the order they can be worked, and what each split issue became">
          <defs>
            <marker id="goal-graph-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
              <path d="M 0 0 L 10 5 L 0 10 z" fill="var(--mantine-color-dimmed)" />
            </marker>
          </defs>
          {props.issues.flatMap((i) =>
            i.depends_on
              .filter((d) => at.has(d))
              .map((d) => {
                const from = at.get(d)!;
                const to = at.get(i.ref)!;
                return (
                  <line key={`${d}->${i.ref}`} x1={from.x + NODE_W} y1={from.y + NODE_H / 2} x2={to.x - 2} y2={to.y + NODE_H / 2}
                    stroke="var(--mantine-color-dimmed)" strokeWidth={1.5} markerEnd="url(#goal-graph-arrow)" />
                );
              }),
          )}
          {props.issues.flatMap((i) =>
            (i.split_into ?? [])
              .filter((part) => at.has(part) && part !== i.ref)
              .map((part) => {
                const start = at.get(i.ref)!;
                const end = at.get(part)!;
                return (
                  <line key={`${i.ref}=>${part}`} data-testid={`split-${i.ref}-${part}`} x1={start.x + NODE_W} y1={start.y + NODE_H / 2} x2={end.x - 2} y2={end.y + NODE_H / 2}
                    stroke="var(--mantine-color-dimmed)" strokeWidth={1.5} strokeDasharray={DASHES} markerEnd="url(#goal-graph-arrow)" />
                );
              }),
          )}
          {props.issues.map((i) => {
            const p = at.get(i.ref)!;
            const came = (from.get(i.ref) ?? []).map(shortRef).join(" and ");
            const why = i.was_split ? i.split_why || (i.split_into?.length ? null : i.held_reason) : null;
            const task = i.task_id ? props.tasks[i.task_id] : undefined;
            const where = column.get(i.ref)!;
            const title = task?.name || task?.title || i.title || shortRef(i.ref);
            return (
              <g key={i.ref} transform={`translate(${p.x},${p.y})`} style={{ cursor: i.task_id ? "pointer" : "default" }}
                onClick={() => i.task_id && navigate(`/tasks/${i.task_id}`)} data-testid={`node-${i.ref}`} data-column={where}
                onMouseEnter={i.task_id ? () => setHovered(i.ref) : undefined} onMouseLeave={i.task_id ? () => setHovered(null) : undefined}>
                <title>{`${title} (${shortRef(i.ref)}): ${standing(i, where, byRef, props.ended, need, task, waitsOn(i))}${why ? `. ${why}` : ""}${came ? `. Split from ${came}` : ""}`}</title>
                {/* A node under the pointer that opens its task has the strong border; done and needs-you keep their color. */}
                <rect x={INSET} y={INSET} width={NODE_W - BOX_BORDER_WIDTH} height={NODE_H - BOX_BORDER_WIDTH} rx={6} fill="var(--mantine-color-body)"
                  stroke={hovered === i.ref && NODE_COLORS[where] === "neutral" ? colors.strong : colors[NODE_COLORS[where]]} strokeWidth={BOX_BORDER_WIDTH} />
                {/* A long title ends in "…" well before the node's right border. */}
                <text x={10} y={19} fontSize={12} fontWeight={600} fill="var(--mantine-color-text)">{title.length > 36 ? `${title.slice(0, 35)}…` : title}</text>
                <text x={10} y={35} fontSize={11} fill={where === "attention" ? "var(--mantine-color-red-5)" : "var(--mantine-color-text)"}>{standing(i, where, byRef, props.ended, need, task, waitsOn(i))}</text>
                <text x={10} y={50} fontSize={10} fill="var(--mantine-color-dimmed)">{shortRef(i.ref).split("/").pop()}</text>
              </g>
            );
          })}
        </svg>
      </div>
      <NeedButtons issues={props.issues.filter((i) => column.get(i.ref) === "attention")} need={need} onDone={props.onNeedDone} />
    </Stack>
  );
}

// Each issue that needs attention, with what it asks and the need's own button: the graph draws no buttons in
// its boxes.
function NeedButtons({ issues, need, onDone }: { issues: IssueProgress[]; need: NeedOf; onDone?: () => void }) {
  if (!issues.length) return null;
  return (
    <Stack gap="xs" data-testid="graph-needs">
      {issues.map((i) => {
        const asked = need(i)!;
        return (
          <Group key={i.ref} gap="sm" wrap="nowrap">
            <Text size="sm" style={{ flex: 1 }}>{`${i.title || shortRef(i.ref)}: ${asked.asks || asked.what}`}</Text>
            <NeedButton need={asked} planning={false} goalId={asked.goal_id} label={asked.label} onDone={onDone ?? (() => undefined)} />
          </Group>
        );
      })}
    </Stack>
  );
}
