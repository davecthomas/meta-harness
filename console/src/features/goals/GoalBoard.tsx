import { newestFirst } from "./newestFirst";
import { useState, type ReactNode } from "react";
import { TIPS } from "../help/tips";
import { WaitLine } from "../tasks/WaitLine";
import { Anchor, Badge, Group, Paper, Progress, SimpleGrid, Stack, Text, Tooltip } from "@mantine/core";
import { Link } from "react-router-dom";
import { refLabel, type Goal, type IssueProgress, type MhEvent, type Task } from "../../api";
import { budgetColor, budgetOf, spentOf } from "./budget";
import { budgetUnit, perMonth } from "./watch";
import { LabelTip, PrLink, StatusBadge, IssueLink } from "../../components/ui";
import { BOX_BORDER_WIDTH, useBoxBorder } from "../../components/boxBorder";
import { projection } from "../tasks/Spend";
import { NowLine } from "../tasks/TaskPath";
import { checksTitle, withBaseFailures } from "../tasks/path";
import { SizeBadge, SizingDoubts, SplitWindows, gapText, heldButtons } from "./sizing";
import { RemoveIssue } from "./RemoveIssue";
import { SummarySource } from "./SummarySource";
import { FixIssue } from "./FixIssue";
import { SplitNote } from "./SplitNote";
import { NeedButton } from "./needActions";
import type { ServerNeed } from "../overview/needsYou";
import { originals } from "./splits";
import { heldBy, WaitsOnOutside } from "../../components/Outside";
import { Said } from "../../components/Said";
import { SetAsideWhy } from "./SetAside";
import { SetAsideButton } from "./SetAsideButton";
import { day, money } from "../../display";
import { IssueOpensProvider, opensPanel, opensTask, useIssueOpens } from "./IssueOpens";
import { spendHidden } from "./goalCost";
import { COLUMN_CARD_LIMIT } from "./boardLimit";

// The board's columns, in order, each with its color in the board.
export const COLUMNS = [
  { key: "queued", label: "Queued", color: "gray" },
  { key: "running", label: "Running", color: "blue" },
  { key: "review", label: "In review", color: "violet" },
  { key: "done", label: "Done", color: "teal" },
  { key: "attention", label: "Needs attention", color: "red" },
  // Both hidden while empty. Stopped: a task that failed, or an issue the goal set aside, which nobody is asked about.
  { key: "stopped", label: "Stopped", color: "gray" },
  // A task someone canceled, the goal's Cancel included.
  { key: "canceled", label: "Canceled", color: "orange" },
] as const;
export type Column = (typeof COLUMNS)[number]["key"];
const HIDDEN_WHEN_EMPTY: readonly Column[] = ["stopped", "canceled"];

// The need each issue's card offers, from the goal's needs (GET /v1/needs, through needsYou.ts). The planner names
// it on the issue by its key (need_key, planner/board.py), split issues and the shared GitHub permission included.
// The Board decides nothing about who is needed; it draws what the list says.
export type NeedOf = (issue: IssueProgress) => ServerNeed | undefined;
export const NO_NEEDS: NeedOf = () => undefined;
export function servedNeed(needs: readonly ServerNeed[]): NeedOf {
  const byKey = new Map(needs.map((n) => [n.key, n]));
  return (issue) => (issue.need_key ? byKey.get(issue.need_key) : undefined);
}

// The outside system an issue waits on, when the planner or its task's standing names one (components/Outside.tsx).
export type HeldOf = (issue: IssueProgress) => string | null;
export const NOT_HELD: HeldOf = () => null;

// Which column an issue is in: the planner decides (planner/board.py), from the same list of needs every page
// reads, so an issue is in Needs attention exactly when that list asks about it.
export function columnOf(issue: Pick<IssueProgress, "column">): Column {
  return issue.column ?? "queued";
}

// Whether an issue gets a card: the planner serves it (planner/board.py). A split issue whose parts run in its place
// gets none, so no column or count holds it.
export function hasCard(issue: Pick<IssueProgress, "card">): boolean {
  return issue.card !== false;
}

// The issues the goal's needs ask about, each with its card: what the goal's page counts as needing the person, and
// what the Board offers a button for. A split issue carries the need key of its part (need_key), but
// its part has the card and the button, so only the part is counted.
export function asked(issues: IssueProgress[], need: NeedOf): IssueProgress[] {
  return issues.filter((i) => hasCard(i) && need(i));
}

// Each issue's column.
export function layout(issues: IssueProgress[]): { column: Map<string, Column> } {
  const column = new Map(issues.map((i) => [i.ref, columnOf(i)]));
  return { column };
}


// A card's checks badge color by their state: only a failure of the change is red. A stop and a newer commit's
// checks are no failure of the change, and raise no alarm.
const CHECKS_COLORS: Record<string, string> = { passed: "teal", failed: "red", pending: "yellow", none: "yellow", stopped: "gray", replaced: "gray" };

// What a card's checks badge says on hover: the checks that failed, else those that stopped, else the state in the
// words the task's path uses for it.
function checksTip(checks: NonNullable<IssueProgress["checks"]>): string {
  if (checks.failed.length) return `Failing: ${checks.failed.join(", ")}`;
  if (checks.stopped?.length) return `Stopped: ${checks.stopped.join(", ")}`;
  return checksTitle(checks.state);
}

// events: the steps the issue's task has recorded, for what it is doing now.
// fix: Fix with AI on a card the sizing marks, for the goal named; onFixed is told once an accept shows.
function IssueCard(props: {
  issue: IssueProgress;
  // Its goal is paused, so its badge says whether its task holds, is pausing, or goes on.
  goalPaused?: boolean;
  task?: Task;
  usd?: number;
  actions?: ReactNode;
  events?: MhEvent[];
  // The issues it was split from.
  from?: string[];
  fix?: { goalId: string; onFixed: () => void };
  // The goal to remove the issue from, and what runs once it left; left out, the card has no remove button.
  remove?: { goalId: string; onRemoved: () => void };
  // Where it stands, in the planner's words (issue.says), and whether the planner says it adds to the status badge
  // (issue.says_shown): only then does the card show it.
  said?: string;
  saidShown?: boolean;
  // What the list of needs asks about it, with its button.
  need?: ServerNeed;
  onNeedDone?: () => void;
  // The outside system it waits on, when one holds its task: said calmly, in place of a failure or a button.
  system?: string | null;
  // The goal to send a set-aside issue's button to, and what runs once it did its work.
  setAside?: { goalId: string; onDone: () => void };
}) {
  const { issue, task } = props;
  const opener = useIssueOpens();
  // What a card opens is the planner's rule (issue.opens): its task, or a panel in Muxxy that lists its parts or
  // says why it has no task yet. The key under the title stays a link to the tracker.
  const to = opensTask(issue);
  const panel = opensPanel(issue);
  const opens = Boolean(to || panel);
  const title = task?.name || task?.title || issue.title || refLabel(issue.ref);
  const checks = issue.checks?.state;
  const split = Boolean(issue.was_split);
  // A task goes on from the words that were read while an outsider's edit of its issue waits, so that hold shows beside it.
  const holds = !issue.task_id || issue.held_kind === "reread";
  const held = issue.held_reason && holds && !split && issue.state !== "closed" ? issue.held_reason : null;
  // What the planner serves for an issue that nothing holds and nothing moves: the sentence of its need.
  const stopped = issue.held_reason ? null : (issue.held_said ?? null);
  // A gap a held issue's reason already names is not said twice. A split issue's gaps hold nothing.
  const gap = held || split || issue.state === "closed" ? null : gapText(issue.missing);
  const colors = useBoxBorder();
  const [hovered, setHovered] = useState(false);
  // The card's own actions draw the buttons the planner serves for it (HeldActions). Its need's button leaves those
  // out and draws only the rest, its task's, so each button shows once. A need with no task of its own has nothing
  // left to draw.
  const heldShown = Boolean(props.actions) && props.need?.ref === issue.ref && heldButtons(issue).length > 0;
  const needButton = !heldShown || Boolean(props.need?.task_id);
  return (
    <Paper
      withBorder
      p="xs"
      radius="sm"
      // Its title is a link to the task whose click area covers the card, below its controls (styles.css): a
      // click anywhere but a control opens the task, and so do Cmd-click and middle-click, in a new tab.
      className={opens ? "mh-card-link" : undefined}
      data-testid="issue-card"
      // The key of the need the card shows, so a link to that need opens at this card (tabs/needMarks.tsx).
      data-need-key={props.system ? undefined : props.need?.key}
      // The border the timeline uses. A card that opens its task has the strong one while the pointer
      // is on its title link's area, where a click opens the task, and not on a control above it.
      style={{
        borderStyle: "solid",
        borderWidth: BOX_BORDER_WIDTH,
        borderColor: hovered ? colors.strong : colors.neutral,
      }}
    >
      <Stack gap={4}>
        <Group gap={6} wrap="nowrap" align="flex-start" justify="space-between">
        <Text size="sm" fw={500} lineClamp={2} title={task?.title ?? issue.title ?? undefined}>
          {to ? (
            <Anchor component={Link} to={to} className="mh-card-link-target" c="inherit" underline="never" aria-label={`Open task ${task?.title ?? issue.title ?? issue.ref}`} onMouseEnter={() => setHovered(true)} onMouseLeave={() => setHovered(false)}>
              {title}
            </Anchor>
          ) : panel ? (
            <Anchor component="button" type="button" ta="left" onClick={() => opener.show(issue.ref)} className="mh-card-link-target" c="inherit" underline="never" aria-label={`${issue.opens?.kind === "parts" ? "Show the parts of" : "Show why there is no task for"} ${title}`} onMouseEnter={() => setHovered(true)} onMouseLeave={() => setHovered(false)}>
              {title}
            </Anchor>
          ) : (
            title
          )}
        </Text>
        {props.remove && !issue.stage && issue.removable && (
          <RemoveIssue goalId={props.remove.goalId} issueRef={issue.ref} effect={issue.remove_effect} onRemoved={props.remove.onRemoved} />
        )}
        </Group>
        <Group gap={6}>
          {issue.stage ? <Text size="xs" c="dimmed" data-testid="card-stage">{issue.stage}</Text> : <IssueLink issueRef={issue.ref} mono />}
        </Group>
        <Group gap={6}>
          {/* The one status the planner serves for the issue (board.py shown_of): the Table and the task's page
              show the same. */}
          {(props.system || issue.shown || issue.task_status) && <StatusBadge status={props.system ? "waits_outside" : (issue.shown ?? issue.task_status)!} />}
          <SizeBadge issue={issue} />
          {props.usd !== undefined && props.usd > 0 && <Text size="xs" c="dimmed">{money(props.usd)}</Text>}
        </Group>
        {issue.changed_at && <Text size="xs" c="dimmed" data-testid="card-changed">{day(issue.changed_at)}</Text>}
        {/* Why a task that has not started waits: which tasks are changing the same files, or what else. The card
            says it here once, as every list of tasks does. */}
        {task && <WaitLine task={task} />}
        {/* What a running task is doing now, and for how long: "Working" alone does not say. */}
        {issue.at_work && props.events && <NowLine events={props.events} compact />}
        {issue.pr_url && (
          <Group gap={6}>
            <PrLink url={issue.pr_url} size="xs" />
            {checks && props.system ? (
              <Badge size="xs" variant="light" color="gray">checks waiting</Badge>
            ) : checks && (
              <Tooltip label={withBaseFailures(checksTip(issue.checks!), issue.checks?.inherited)}>
                <Badge size="xs" variant="light" color={CHECKS_COLORS[checks] ?? "gray"}>checks {checks}</Badge>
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
            {needButton && <NeedButton need={props.need} planning={false} goalId={props.need.goal_id} label={props.need.label} onDone={props.onNeedDone ?? (() => undefined)} heldShown={heldShown} onIssue />}
          </Stack>
        ) : props.said && props.saidShown ? (
          <Text size="xs" data-testid="card-standing">{props.said}</Text>
        ) : null}
        {issue.refused_reason && <Text size="xs" c="red"><Said raw={issue.refused_reason} inline /></Text>}
        <SplitNote issue={issue} from={props.from} />
        {held && !issue.task_id && issue.size === "large" ? (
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
            {/* What its buttons do, while it offers them. With others or none, its served sentence says what comes next. */}
            {heldButtons(issue).includes("run_anyway") ? (
              <Text size="xs">
                {(issue.split ?? []).length > 0 ? "Split creates those as separate issues, and Muxxy works on them in place of this one. " : ""}{issue.run_label || "Run as one task"} makes one larger pull request, which is more likely to need fixes after review.
              </Text>
            ) : (
              <Text size="xs"><Said served={issue.held_said} raw={held} inline /></Text>
            )}
          </Stack>
        ) : held && !(issue.set_aside && !issue.task_id && !props.system && !props.need) ? (
          // The hold in its one served sentence. The reason as recorded, with its author and its files, opens from
          // the button after it. A set-aside issue says it once, in its set-aside line below, beside its button.
          <div data-testid="held-reason">
            <Text size="xs" c="orange"><Said served={issue.held_said} raw={held} inline /></Text>
          </div>
        ) : stopped ? (
          <div data-testid="held-reason">
            <Text size="xs" c="orange"><Said served={stopped} inline /></Text>
          </div>
        ) : null}
        {issue.set_aside && !props.system && !props.need && (
          <Stack gap={4} data-testid="card-set-aside">
            <SetAsideWhy issue={issue} />
            {props.setAside && <SetAsideButton goalId={props.setAside.goalId} issue={issue} onDone={props.setAside.onDone} />}
          </Stack>
        )}
        {gap && <Text size="xs" c="yellow.8" data-testid="issue-gap"><LabelTip label={gap} info={TIPS.missing} /></Text>}
        {!split && <SizingDoubts issue={issue} />}
        {props.fix && !split && <FixIssue goalId={props.fix.goalId} issue={issue} onAccepted={props.fix.onFixed} />}
        {props.actions}
      </Stack>
    </Paper>
  );
}

// The goal's progress: its tasks done of all, and how many were canceled, and what they spent against its budget. A task is an issue's work:
// a split issue's parts are its tasks, and the split issue itself is not counted.
// goal: the goal, for how it stands against its budget: past it, the spend line says so and the bar changes color.
export function GoalProgress(props: { issues: IssueProgress[]; all?: IssueProgress[]; spend: Record<string, number>; budget: string | null; onSpend?: () => void; goal?: Goal; moved?: number }) {
  // An issue with no card (a split issue) is never counted: its parts did its work.
  const counted = props.issues.filter(hasCard);
  const done = counted.filter((i) => columnOf(i) === "done").length;
  // A canceled task is never done, unless its issue closed elsewhere (the planner puts that one in Done).
  const canceled = counted.filter((i) => (i.shown ?? i.task_status) === "canceled" && columnOf(i) !== "done").length;
  const moved = props.moved ?? 0;
  const movedSaid = moved === 1 ? "1 issue now in another goal" : `${moved} issues now in other goals`;
  const spent = props.goal && perMonth(props.goal) ? spentOf(props.goal) : Object.values(props.spend).reduce((a, b) => a + b, 0);
  const budget = props.budget ? Number(props.budget) : null;
  const projected = projection(spent, done, counted.length - canceled);
  const standing = props.goal ? budgetOf(props.goal).state : "ok";
  const words = props.goal ? budgetOf(props.goal).words : null;
  return (
    <Group gap="xl" mb="md" data-testid="goal-progress">
      <Stack gap={2} w={220}>
        <Text size="xs" c="dimmed">{done} of {counted.length} tasks done{canceled > 0 ? `, ${canceled} canceled` : ""}{moved > 0 ? `, ${movedSaid}` : ""}</Text>
        <Progress value={counted.length ? (100 * done) / counted.length : 0} color="teal" aria-label="Tasks done" />
      </Stack>
      {/* A teammate's goal whose spend is its owner's alone (spendHidden) shows no spend. */}
      {!(props.goal && spendHidden(props.goal)) && (
      <Stack gap={2} w={220}>
        <Text size="sm" c="dimmed">
          {money(spent)} spent{props.goal && perMonth(props.goal) ? " this month" : ""}{budget ? ` of ${money(budget)}${props.goal ? budgetUnit(props.goal) : ""}` : ""}{words && `: ${words}`}
          {projected !== null && done < counted.length - canceled && !props.goal?.ended && ` · about ${money(projected)} to finish`}
          {props.onSpend && spent > 0 && (
            <>
              {" · "}
              <Anchor component="button" type="button" size="sm" onClick={props.onSpend}>see where it went</Anchor>
            </>
          )}
        </Text>
        {budget !== null && (
          <Progress aria-label="Budget used" value={Math.min(100, (100 * spent) / budget)} color={props.goal ? (standing !== "ok" ? budgetColor(standing) : spent >= 0.8 * budget ? "yellow" : "blue") : spent >= budget ? "red" : spent >= 0.8 * budget ? "yellow" : "blue"} />
        )}
      </Stack>
      )}
    </Group>
  );
}

// The issues of each column, newest first, as the Board draws them. Stopped and Canceled show only while they hold a card.
function columnsOf(issues: IssueProgress[]) {
  const withCards = issues.filter(hasCard);
  const { column } = layout(withCards);
  return COLUMNS.map((c) => ({ c, cards: withCards.filter((i) => column.get(i.ref) === c.key).sort(newestFirst) })).filter(
    ({ c, cards }) => cards.length > 0 || !HIDDEN_WHEN_EMPTY.includes(c.key),
  );
}

// Whether the Board hides cards: some column holds more than COLUMN_CARD_LIMIT.
export function boardHides(issues: IssueProgress[]): boolean {
  return columnsOf(issues).some(({ cards }) => cards.length > COLUMN_CARD_LIMIT);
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
  // Called once Fix with AI changed an issue and the board shows it.
  onFixed?: () => void;
  // Called once an issue was removed from the goal and the board shows it.
  onRemoved?: () => void;
  // The goal's needs, from the one list (needsYou.ts): what puts an issue in Needs attention, with its button.
  needs?: readonly ServerNeed[];
  // Called once a need's button did its work.
  onNeedDone?: () => void;
  // The goal is paused: its Running column is named Paused. Each card shows the status the planner serves.
  goalPaused?: boolean;
  // The goal whose set-aside issues offer their button on a card in Stopped; left out, the cards offer none.
  setAsideGoalId?: string;
  // Show every card of every column; left out, each column shows its COLUMN_CARD_LIMIT newest.
  showAll?: boolean;
}) {
  const need = servedNeed(props.needs ?? []);
  const held: HeldOf = (issue) => heldBy(issue, props.tasks);
  const from = originals(props.all ?? props.issues);
  const goalId = props.goalId;
  const shownColumns = columnsOf(props.issues);
  return (
    // Split windows live above the columns: a card that changes column keeps its open window and drafts.
    <IssueOpensProvider issues={props.all ?? props.issues}>
    <SplitWindows>
      <SimpleGrid cols={{ base: 1, sm: 3, lg: shownColumns.length }} spacing="xs" mb="lg" data-testid="board">
        {shownColumns.map(({ c, cards }) => {
          return (
            <Stack key={c.key} gap="xs" data-testid={`column-${c.key}`} style={{ minWidth: 0, overflowWrap: "anywhere" }}>
              <Group gap={6}>
                {/* In a paused goal nothing starts: its Running column is Paused, holding only runs finishing their step. */}
                <Badge color={props.goalPaused && c.key === "running" ? "yellow" : c.color} variant="light">
                  {props.goalPaused && c.key === "running" ? "Paused" : c.label}
                </Badge>
                {c.key === "attention" && <LabelTip label="" info={TIPS.needsAttention} named="What Needs attention is" />}
                {c.key === "stopped" && <LabelTip label="" info={TIPS.stopped} named="What Stopped is" />}
                {c.key === "canceled" && <LabelTip label="" info={TIPS.canceled} named="What Canceled is" />}
                <Text size="xs" c="dimmed">{cards.length}</Text>
              </Group>
              {(props.showAll ? cards : cards.slice(0, COLUMN_CARD_LIMIT)).map((i) => (
                <IssueCard
                  key={i.ref}
                  issue={i}
                  task={i.task_id ? props.tasks[i.task_id] : undefined}
                  usd={i.task_id ? props.spend[i.task_id] : undefined}
                  events={i.task_id ? props.steps?.[i.task_id] : undefined}
                  actions={props.actions?.(i)}
                  from={from.get(i.ref)}
                  said={i.says}
                  saidShown={i.says_shown}
                  need={need(i)}
                  onNeedDone={props.onNeedDone}
                  system={held(i)}
                  goalPaused={props.goalPaused}
                  setAside={props.setAsideGoalId ? { goalId: props.setAsideGoalId, onDone: props.onNeedDone ?? (() => undefined) } : undefined}
                  fix={goalId ? { goalId, onFixed: () => props.onFixed?.() } : undefined}
                  remove={goalId ? { goalId, onRemoved: () => props.onRemoved?.() } : undefined}
                />
              ))}
            </Stack>
          );
        })}
      </SimpleGrid>
    </SplitWindows>
    </IssueOpensProvider>
  );
}
