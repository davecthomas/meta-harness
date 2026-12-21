import { useEffect, useState, type ReactNode } from "react";
import { Anchor, Badge, Box, Button, Checkbox, Group, List, Loader, Paper, SegmentedControl, Stack, Text, Title } from "@mantine/core";
import { IconArrowRight, IconBulb, IconPlus } from "@tabler/icons-react";
import { Link, useNavigate } from "react-router-dom";
import { api, goalLabel, goalStatus, refLabel, type Stage } from "../../api";
import { useAction, type Action } from "../../action";
import { described } from "../../commands";
import { CommandButton } from "../../components/CommandButton";
import { ConfirmButton } from "../../components/ConfirmButton";
import { ReadFailed } from "../../components/ReadFailed";
import { Said } from "../../components/Said";
import { SettingLink } from "../../components/SettingLink";
import { IssueLink, PrLink, StatusBadge } from "../../components/ui";
import { VoiceMark } from "../../components/Voice";
import { useData } from "../../data";
import { money } from "../../display";
import { beingWritten } from "../narratives/api";
import { joined } from "../tasks/HolderLine";
import { AUTONOMY, approvesItself, type Autonomy } from "./autonomy";
import type { FollowUp, LeftIssue, NextStep, NextStepsRead, StartedGoal } from "./api";
import { GOAL } from "./goalCommands";
import { HolderLink } from "./HolderLink";

// New goal at its description, filled in from the goal it follows on from (NewGoal reads `follow`).
export function followOnAddress(goalId: string): string {
  return `/goals/new?step=3&from=describe&follow=${encodeURIComponent(goalId)}`;
}

// How a goal started here begins. "Plan it first" stops the goal after its plan: once its plan is approved the
// goal pauses, and nothing is built until Build this plan. "Plan and build" builds once the plan is approved. The
// panel opens on "Plan it first". STOP: the stage each way's goal stops after, as the start sends it.
export type How = "first" | "build";
const HOW: { value: How; label: string }[] = [
  { value: "first", label: "Plan it first" },
  { value: "build", label: "Plan and build" },
];
const STOP: Record<How, Stage> = { first: "plan", build: "build" };

// What a goal started here does and costs, for the way chosen and this goal's level of autonomy, which the new
// goal takes: who approves its plan, whether it then builds, its budget, and what its planning run may spend.
export function startSays(how: How, autonomy: Autonomy, budget: string, planning: string | null): string {
  const itself = approvesItself(autonomy) ? `At ${AUTONOMY[autonomy].label}, Muxxy approves the plan itself` : "";
  const waits = "the goal pauses, and Muxxy builds nothing until you press Build this plan.";
  const does =
    how === "first"
      ? itself
        ? `${itself}. Then ${waits}`
        : `Once you approve the plan, ${waits}`
      : itself
        ? `${itself} and starts the tasks.`
        : "Muxxy starts the tasks once you approve the plan.";
  // A planning run always has a spend limit (config/kinds.py check_planning): null is one the planner could not
  // read, so no figure is named.
  const costs = planning ? `The new goal's budget is ${money(budget)}, and its planning run may spend up to ${money(planning)}.` : `The new goal's budget is ${money(budget)}.`;
  return `${does} ${costs}`;
}

// A button whose words wrap on a narrow screen, so none is cut off; with room, it keeps one line.
const WRAPS = {
  root: { height: "auto", minHeight: 36, paddingBlock: 6, maxWidth: "100%" },
  label: { whiteSpace: "normal", textAlign: "left", lineHeight: 1.35 },
} as const;

// The column every start button stands in, the same width whether a refusal shows under it or not: the refusal
// wraps in it, so the button, the choice and the words beside it stay put. On a phone it takes the whole width.
const SLOT = { base: "100%", xs: 260 } as const;

// What every start button and checkbox in the panel shares: the goal, how a goal starts, the one action they all
// run through (one start at a time, and a refusal beside the control pressed), the items checked, and where a
// start goes next. any: some item can start a goal for this person, so every item keeps the checkbox's room and
// titles line up. None can for a person who may not act on what the goal leaves (followUp).
interface Starts {
  goalId: string;
  stopsAfter: Stage;
  action: Action;
  any: boolean;
  checked: readonly string[];
  check: (key: string, on: boolean) => void;
  started: (goalId: string) => void;
}

// The keys of the items a goal can start from now, by the read: each follow-up and left issue the read says can
// start one, and each suggestion with no goal started from it. A goal being planned shows no suggestions.
function startable(read: NextStepsRead | null | undefined, planning: boolean): Set<string> {
  if (!read || !Array.isArray(read.steps)) return new Set();
  return new Set([
    ...(read.follow_ups ?? []).filter((item) => item.can_start).map((item) => item.ref),
    ...(read.left ?? []).filter((issue) => issue.can_start).map((issue) => issue.ref),
    ...(planning ? [] : read.steps.filter((step) => !step.goal).map((step) => step.id)),
  ]);
}

// A group's heading inside the panel.
function Heading({ children }: { children: ReactNode }) {
  return <Title order={3} size="h6">{children}</Title>;
}

// The repos an item touches, when it names them.
function Repos({ repos }: { repos?: string[] }) {
  if (!repos?.length) return null;
  return (
    <Text size="sm" c="dimmed" data-testid="item-repos">
      {repos.length === 1 ? "Repo" : "Repos"}: <Text span size="sm" ff="monospace">{repos.join(", ")}</Text>
    </Text>
  );
}

// What done looks like for an item: an issue's acceptance checks, or a suggestion's sentence. One reads in its line.
function DoneLooks({ checks }: { checks: string[] }) {
  if (!checks.length) return null;
  if (checks.length === 1) return <Text size="sm" data-testid="item-done"><Text span size="sm" fw={600}>What done looks like: </Text>{checks[0]}</Text>;
  return (
    <div data-testid="item-done">
      <Text size="sm" fw={600}>What done looks like:</Text>
      <List size="sm" spacing={2}>
        {checks.map((check, n) => <List.Item key={n}>{check}</List.Item>)}
      </List>
    </div>
  );
}

// The pull requests a follow-up's findings came from, each with how many went on it.
function Pulls({ pulls }: { pulls: FollowUp["pull_requests"] }) {
  if (!pulls.length) return null;
  const each = pulls.map((pull) => (
    <span key={pull.url}>
      <PrLink url={pull.url} />
      {pull.findings > 0 && ` (${pull.findings} ${pull.findings === 1 ? "finding" : "findings"})`}
    </span>
  ));
  return <Text size="sm" c="dimmed" data-testid="follow-up-from">From {pulls.length === 1 ? "pull request" : "pull requests"} {joined(each)}.</Text>;
}

// The goal started from an item, where it stands and a link to it: drawn the same in every group.
function GoalStarted({ goal }: { goal: NonNullable<StartedGoal> }) {
  return (
    <Group gap={6} wrap="wrap" data-testid="item-started">
      <Text size="sm">Goal started from this:</Text>
      <Anchor component={Link} to={`/goals/${goal.id}`} size="sm">{goal.title || goal.id}</Anchor>
      <StatusBadge status={goalStatus(goal)} label={goalLabel(goal)} />
    </Group>
  );
}

// What an item says when no goal can start from it: the goal started from it, or why not. why: "" where the item
// says it another way. A goal started from it that this person may not see is null, and the why says one was.
function CannotStart({ goal, why }: { goal?: StartedGoal; why: string }) {
  if (goal) return <GoalStarted goal={goal} />;
  return why ? <Text size="sm" c="dimmed" data-testid="item-why-not">{why}</Text> : null;
}

// One item of What's left, drawn the same in every group: its checkbox, what it says, and its button that starts
// a goal from it alone. Only an item the read says can start a goal (can) has the two, and only for a person who may
// start one from this goal (starts.any).
function Item({ testId, itemKey, name, can: startsOne, starts, children }: { testId: string; itemKey: string; name: string; can: boolean; starts: Starts; children: ReactNode }) {
  const can = startsOne && starts.any;
  return (
    <Paper withBorder p="sm" radius="md" data-testid={testId}>
      <Group align="flex-start" wrap="nowrap" gap="sm">
        {starts.any && (
          <Box w={20} pt={2} style={{ flexShrink: 0 }}>
            {can && (
              <Checkbox
                aria-label={`Select ${name}`}
                checked={starts.checked.includes(itemKey)}
                disabled={starts.action.busy}
                onChange={(event) => starts.check(itemKey, event.currentTarget.checked)}
              />
            )}
          </Box>
        )}
        <Group justify="space-between" align="flex-start" wrap="wrap" gap="sm" style={{ flex: 1, minWidth: 0 }}>
          <Stack gap={4} style={{ flex: "1 1 320px", minWidth: 0 }}>{children}</Stack>
          {can && (
            // Busy until every page counting what needs the operator shows the new goal, then on to the goal. A
            // refusal shows under it, in its own column, so the button stays where it was pressed.
            <Box w={SLOT} style={{ flexShrink: 0 }}>
              <CommandButton
                command={GOAL.start_from_whats_left}
                given={{ goal: starts.goalId, items: [itemKey], stops_after: starts.stopsAfter }}
                action={starts.action}
                size="sm"
                variant="default"
                styles={WRAPS}
                doing="Starting…"
                rightSection={<IconArrowRight size={16} />}
                onDone={(answer) => starts.started(answer.goal_id)}
              />
            </Box>
          )}
        </Group>
      </Group>
    </Paper>
  );
}

// One follow-up: its key and status, what it says, where it came from and what done looks like. One the tracker
// did not answer for says so in place of what is missing. One another goal has names that goal. A closed one
// reads Done, a held one names its goal, and an unread one says Muxxy couldn't read it, so none says why no goal can
// start from it again.
function FollowUpItem({ item, starts }: { item: FollowUp; starts: Starts }) {
  // The goal started from it holds it: it is named once, as the goal started from it.
  const holder = item.held_by && item.held_by.id !== item.goal?.id ? item.held_by : null;
  const why = item.can_start || item.closed || item.held_by || item.unread ? "" : item.why_not;
  return (
    <Item testId="follow-up" itemKey={item.ref} name={item.title || refLabel(item.ref)} can={item.can_start} starts={starts}>
      <Group gap="xs" wrap="wrap">
        <IssueLink issueRef={item.ref} mono />
        {item.closed ? (
          <Badge color="green" variant="light" tt="none" data-testid="follow-up-status">Done</Badge>
        ) : (
          item.status && <Badge color="gray" variant="light" tt="none" data-testid="follow-up-status">{item.status}</Badge>
        )}
      </Group>
      {item.title && <Text fw={650}>{item.title}</Text>}
      {item.unread && <div data-testid="follow-up-unread"><Said raw={item.unread} /></div>}
      <Pulls pulls={item.pull_requests} />
      <Repos repos={item.repos} />
      <DoneLooks checks={item.checks} />
      {holder && (
        <Text size="sm" data-testid="follow-up-held">
          Already in <HolderLink id={holder.id} title={holder.title} />.
        </Text>
      )}
      <CannotStart goal={item.goal} why={why} />
    </Item>
  );
}

// The issues each merged pull request's review findings went on. When the follow-ups could not be read, that is
// said in their place.
function FollowUps({ items, unread, starts }: { items: FollowUp[]; unread: string; starts: Starts }) {
  return (
    <Stack gap="xs" data-testid="whats-left-follow-ups">
      <Heading>Follow-ups from reviews</Heading>
      {unread && <div data-testid="follow-ups-unread"><Said raw={unread} /></div>}
      {items.map((item) => <FollowUpItem key={item.ref} item={item} starts={starts} />)}
      {!items.length && !unread && <Text size="sm" c="dimmed">Muxxy has filed no follow-ups from this goal's reviews.</Text>}
    </Stack>
  );
}

// One issue an ended goal left: its key and title, and why the goal did not finish it.
function LeftItem({ issue, starts }: { issue: LeftIssue; starts: Starts }) {
  return (
    <Item testId="left-issue" itemKey={issue.ref} name={issue.title || refLabel(issue.ref)} can={issue.can_start} starts={starts}>
      <Group gap="xs" wrap="wrap">
        <IssueLink issueRef={issue.ref} mono />
      </Group>
      {issue.title && <Text fw={650}>{issue.title}</Text>}
      {issue.why && (
        <Text size="sm" c="dimmed" data-testid="left-issue-why">
          <Said served={issue.why} inline />
          {issue.suggested === "close" && issue.can_close && " Muxxy suggests closing it."}
        </Text>
      )}
      <CannotStart goal={issue.goal} why={issue.can_start ? "" : issue.why_not} />
    </Item>
  );
}

// The issues an ended goal left open, each with why, and the button that closes, as not planned, those it created
// with no pull request open (can_close).
// follow: the person may act on what the goal leaves (moves.ts follow_up); anyone else reads the issues alone.
function LeftIssues({ goalId, issues, tracker, starts, follow }: { goalId: string; issues: LeftIssue[]; tracker: string; starts: Starts; follow: boolean }) {
  // Each issue the last close could not close, with why, as the close answered.
  const [kept, setKept] = useState<string[]>([]);
  const closable = follow ? issues.filter((issue) => issue.can_close) : [];
  const count = closable.length;
  const many = count !== 1;
  const them = issues.length === 1 ? "it" : "them";
  const every = count === issues.length;
  // Which of them the button closes, in the sentence and on the button.
  const which = every ? them : many ? `the ${count} it created` : "the one it created";
  const label = every ? (many ? `all ${count}` : "it") : which;
  // What a person can do with them: start a goal from those that can start one, close those it created.
  const starting = follow ? issues.filter((issue) => issue.can_start).length : 0;
  const choices = [
    starting > 0 && `start a goal from ${starting === issues.length ? them : `${starting === 1 ? "one" : starting} of them`}`,
    count > 0 && `close ${which} as not planned`,
    starting === 0 && count > 0 && `leave ${them} open`,
  ].filter((choice): choice is string => !!choice);
  const says = choices.join(", or ");
  return (
    <Stack gap="xs" data-testid="whats-left-left">
      <Heading>Issues the goal left</Heading>
      {says && <Text size="sm" data-testid="left-issues-choices">{says[0].toUpperCase()}{says.slice(1)}.</Text>}
      {issues.map((issue) => <LeftItem key={issue.ref} issue={issue} starts={starts} />)}
      {kept.length > 0 && (
        <Text size="sm" c="red" role="alert" data-testid="left-issues-kept">
          {kept.length === 1 ? "One could not be closed" : `${kept.length} could not be closed`}: {kept.join("; ")}
        </Text>
      )}
      {count > 0 && (
        <Group>
          <ConfirmButton
            color="orange"
            variant="filled"
            size="sm"
            styles={WRAPS}
            label={`Close ${label} as not planned`}
            title={`Close ${count} ${many ? "issues" : "issue"} in ${tracker}?`}
            says={<>{joined(closable.map((issue) => <IssueLink key={issue.ref} issueRef={issue.ref} />))} {many ? "close" : "closes"} in {tracker} as work that will not be done, each with a note that its goal ended. An issue with a pull request still open is left as it is. You can reopen any of them in {tracker}.</>}
            confirm={`Close ${many ? "them" : "it"}`}
            cancel={`Leave ${many ? "them" : "it"} open`}
            onConfirm={async (run) => {
              const done = await run(described(GOAL.close_left_open, { goal: goalId }));
              setKept(done.errors);
            }}
          />
        </Group>
      )}
    </Stack>
  );
}

// One suggestion: what it is, why, the goal it would start and, when the planner said, its repos and what done
// looks like. One already started shows its goal in place of its button.
function Suggestion({ step, starts }: { step: NextStep; starts: Starts }) {
  return (
    <Item testId="suggestion" itemKey={step.id} name={step.title} can={!step.goal} starts={starts}>
      <Text fw={650}>{step.title}</Text>
      <div><Said raw={step.why} /></div>
      <Text size="sm" c="dimmed" style={{ whiteSpace: "pre-wrap" }} data-testid="suggestion-statement">{step.statement}</Text>
      <Repos repos={step.repos} />
      <DoneLooks checks={step.done ? [step.done] : []} />
      <CannotStart goal={step.goal} why="" />
    </Item>
  );
}

// How a goal started here begins, chosen once for the panel above every start button, with what that does and
// costs; and the button that starts one goal from every item checked, which waits until one is, as Clear selected
// does on Tasks.
function StartBar({ read, autonomy, how, onHow, starts, chosen }: { read: NextStepsRead; autonomy: Autonomy; how: How; onHow: (how: How) => void; starts: Starts; chosen: string[] }) {
  const count = chosen.length;
  return (
    <Paper withBorder p="sm" radius="md" data-testid="whats-left-start">
      <Group justify="space-between" align="flex-start" wrap="wrap" gap="sm">
        <Stack gap={6} style={{ flex: "1 1 320px", minWidth: 0 }}>
          <Group gap="sm" wrap="wrap">
            <Text size="sm" fw={650}>Start a goal</Text>
            <SegmentedControl size="xs" aria-label="How to start a goal" data={HOW} value={how} disabled={starts.action.busy} onChange={(value) => onHow(value as How)} />
          </Group>
          <Text size="sm" data-testid="whats-left-cost">{startSays(how, autonomy, read.budget_usd, read.planning_usd)}</Text>
        </Stack>
        <Box w={SLOT} style={{ flexShrink: 0 }} data-testid="whats-left-start-checked">
          <CommandButton
            command={GOAL.start_from_whats_left}
            given={{ goal: starts.goalId, items: chosen, stops_after: starts.stopsAfter }}
            label={count === 1 ? "Start a goal from the one checked" : count ? `Start a goal from these ${count}` : "Start a goal from these"}
            action={starts.action}
            disabled={!count}
            size="sm"
            styles={WRAPS}
            doing="Starting…"
            rightSection={<IconArrowRight size={16} />}
            onDone={(answer) => starts.started(answer.goal_id)}
          />
        </Box>
      </Group>
    </Paper>
  );
}

// What a goal leaves for later, at the head of its page under its update: its follow-ups from reviews, the issues
// it left (an ended goal's only) and the planner's suggestions. The first two come from Muxxy's records with every
// read; only the suggestions wait for the model. ended: the goal is met or canceled, so its suggestions are asked
// for, and written, as the page opens. A running goal shows what is stored and writes none until the operator asks:
// its work is not done, and each writing is a model call. planning: the goal's plan is not approved yet, so there
// is nothing to suggest: only where the goal came from and its follow-ups are said. autonomy: this goal's level,
// which a goal started here takes with its other settings. tracker: the goal's tracker, by name.
//
// A person starts one goal from any item the read says can start one, or from every item checked, in any mix of
// the three groups. How it starts is chosen once, above them all. followUp: the person may act on what the goal
// leaves (moves.ts follow_up). Anyone else, such as a sysadmin reading another user's goal, reads what is stored,
// with no button, and has nothing written: the model is paid by whoever asks.
export function WhatsLeft({ goalId, ended, followUp, planning = false, autonomy = "standard", tracker }: { goalId: string; ended: boolean; followUp: boolean; planning?: boolean; autonomy?: Autonomy; tracker: string }) {
  const [asked, setAsked] = useState(false);
  const [how, setHow] = useState<How>("first");
  const [checked, setChecked] = useState<string[]>([]);
  // Every start goes through this one action: while one runs, no other control starts a second.
  const action = useAction();
  const navigate = useNavigate();
  const writes = followUp && (ended || asked);
  // Read through the store, again whenever the goal changes, its suggestions' writing and its follow-ups included.
  const stored = useData(api.nextSteps(goalId, writes));
  // A writing that fails sends no change of the goal: suggestions being written are read on a pace until they are there.
  const writing = beingWritten(stored);
  useData(writing ? api.nextSteps(goalId, writes, true) : null);
  const read = stored.data;
  // An item checked that a later read says can no longer start a goal leaves the picks, and is not sent.
  const open = followUp ? startable(read, planning) : new Set<string>();
  const chosen = checked.filter((key) => open.has(key));
  useEffect(() => {
    if (chosen.length < checked.length) setChecked(chosen);
  }, [chosen, checked]);
  const starts: Starts = {
    goalId,
    stopsAfter: STOP[how],
    action,
    any: open.size > 0,
    checked: chosen,
    check: (key, on) => setChecked((was) => (on ? [...was.filter((other) => other !== key), key] : was.filter((other) => other !== key))),
    started: (id) => navigate(`/goals/${id}`),
  };
  // A running goal's page asked for nothing: a read that fails there is not worth a red line.
  const error = writes ? stored.error : null;

  if (!read && !error) return null;
  // An answer that is not What's left (a page over an API that does not serve it) shows nothing.
  if (read && !Array.isArray(read.steps)) return null;
  const steps = read?.steps ?? [];
  const followUps = read?.follow_ups ?? [];
  const left = read?.left ?? [];
  const unread = read?.unread ?? "";
  const recorded = followUps.length > 0 || left.length > 0 || !!unread;
  // An ended goal always offers a follow-on goal, so its panel shows with nothing left in it.
  if (read && !ended && !read.enabled && !read.continues && !steps.length && !recorded) return null;
  const written = !!read?.written_at;
  // With no suggestions kept and none written now (turned off, over the day's limit, or failed), the read says why.
  const none = !steps.length && !writing && !read?.stale ? read?.why ?? "" : "";
  const continues = read?.continues && (
    <Text size="sm" data-testid="whats-left-continues">
      This goal continues <Anchor component={Link} to={`/goals/${read.continues.id}`}>{read.continues.title}</Anchor>.
    </Text>
  );
  if (planning && !recorded) return continues ? <Paper withBorder p="sm" mb="md" data-testid="whats-left">{continues}</Paper> : null;
  // The operator may ask a running goal for suggestions, once per page.
  const ask = followUp && !ended && !asked && !!read?.enabled && (
    <Button size="xs" variant="default" color="teal" style={{ flexShrink: 0, alignSelf: "flex-start" }} leftSection={<IconBulb size={14} />} onClick={() => setAsked(true)}>
      {written ? "Suggest again" : "Get suggestions now"}
    </Button>
  );
  // A running goal with nothing on record and no suggestions keeps to one line: the offer, and the button that asks.
  if (!ended && !planning && !steps.length && !writing && !error && !none && !recorded) {
    return (
      <Paper withBorder p="sm" mb="md" data-testid="whats-left">
        <Group justify="space-between" wrap="wrap" gap="sm">
          <Stack gap={2}>
            <Text size="sm"><Text span fw={650}>What's left. </Text>{written ? "I found nothing in this goal's records that calls for more work yet." : "When this goal ends, I'll suggest what to do next."}</Text>
            {continues}
          </Stack>
          {ask}
        </Group>
      </Paper>
    );
  }
  // Suggestions show unless the goal is being planned, or is running with them turned off and none kept.
  const suggests = !planning && (ended || !!read?.enabled || steps.length > 0 || writing || !!none);

  return (
    <Paper withBorder p={{ base: "sm", sm: "lg" }} mb="md" radius="md" data-testid="whats-left" style={{ borderLeft: "5px solid var(--mantine-color-teal-6)" }}>
      <Group justify="space-between" align="flex-start" wrap="wrap" gap="sm">
        <Group gap="sm" wrap="nowrap" align="flex-start" style={{ flex: "1 1 280px", minWidth: 0 }}>
          <VoiceMark who="planner" size={38} />
          <Stack gap={2}>
            <Text size="xs" tt="uppercase" fw={700} c="teal" style={{ letterSpacing: 0.4 }}>What's left</Text>
            <Text size="lg" fw={650} lh={1.3}>The work this goal leaves, and what I would do next.</Text>
          </Stack>
        </Group>
        {ended && followUp && (
          <Button component={Link} to={followOnAddress(goalId)} size="xs" variant="default" color="teal" style={{ flexShrink: 0 }} leftSection={<IconPlus size={14} />}>
            Add follow-on goal
          </Button>
        )}
      </Group>
      {/* Under the planner's mark on a wide screen; on a phone, the whole width. */}
      <Stack gap="md" pl={{ base: 0, sm: 50 }} mt="xs">
        {continues}
        {error && <ReadFailed what="what this goal leaves" error={error} more={stored.more} />}
        {read && starts.any && <StartBar read={read} autonomy={autonomy} how={how} onHow={setHow} starts={starts} chosen={chosen} />}
        {read && <FollowUps items={followUps} unread={unread} starts={starts} />}
        {left.length > 0 && <LeftIssues goalId={goalId} issues={left} tracker={tracker} starts={starts} follow={followUp} />}
        {read && suggests && (
          <Stack gap="xs" data-testid="whats-left-suggestions">
            <Group justify="space-between" wrap="wrap" gap="sm">
              <Heading>Suggestions</Heading>
              {ask}
            </Group>
            {writing && (
              <Group gap="xs" role="status" data-testid="suggestions-writing">
                <Loader size="xs" />
                <Text size="sm">I'm writing suggestions from this goal's records.</Text>
              </Group>
            )}
            {read.stale && read.why && <div data-testid="suggestions-stale"><Text size="sm" c="dimmed" span>These are from before the goal's latest changes: </Text><Said raw={read.why} /><SettingLink field={read.fix_field} /></div>}
            {none && <div data-testid="suggestions-why"><Text size="sm" c="dimmed" span>No suggestions to show yet: </Text><Said raw={none} /><SettingLink field={read.fix_field} /></div>}
            {steps.map((step) => <Suggestion key={step.id} step={step} starts={starts} />)}
            {!steps.length && !writing && !none && (written || !ended) && (
              <Text size="sm" data-testid="suggestions-none">
                {written ? "I found nothing more to suggest from this goal's records." : "When this goal ends, I'll suggest what to do next."}
              </Text>
            )}
          </Stack>
        )}
      </Stack>
    </Paper>
  );
}
