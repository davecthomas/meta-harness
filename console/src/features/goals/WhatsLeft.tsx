import { useState, type ReactNode } from "react";
import { Anchor, Badge, Button, Group, List, Loader, Paper, Stack, Text, Title } from "@mantine/core";
import { IconArrowRight, IconBulb, IconPlus } from "@tabler/icons-react";
import { Link, useNavigate } from "react-router-dom";
import { api } from "../../api";
import { described } from "../../commands";
import { CommandButton } from "../../components/CommandButton";
import { ConfirmButton } from "../../components/ConfirmButton";
import { ReadFailed } from "../../components/ReadFailed";
import { Said } from "../../components/Said";
import { IssueLink, PrLink } from "../../components/ui";
import { VoiceMark } from "../../components/Voice";
import { useData } from "../../data";
import { usd } from "../../money";
import { beingWritten } from "../narratives/api";
import { joined } from "../tasks/HolderLine";
import { AUTONOMY, approvesItself, type Autonomy } from "./autonomy";
import type { FollowUp, LeftIssue, NextStep, NextStepsRead } from "./api";
import { GOAL } from "./goalCommands";
import { HolderLink } from "./HolderLink";

// New goal at its description, filled in from the goal it follows on from (NewGoal reads `follow`).
export function followOnAddress(goalId: string): string {
  return `/goals/new?step=3&from=describe&follow=${encodeURIComponent(goalId)}`;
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

// One follow-up: its key and status, what it says, where it came from and what done looks like. One the tracker
// did not answer for says so in place of what is missing. One another goal has names that goal.
function FollowUpItem({ item }: { item: FollowUp }) {
  return (
    <Paper withBorder p="sm" radius="md" data-testid="follow-up">
      <Stack gap={4}>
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
        {item.held_by && (
          <Text size="sm" data-testid="follow-up-held">
            Already in <HolderLink id={item.held_by.id} title={item.held_by.title} />.
          </Text>
        )}
      </Stack>
    </Paper>
  );
}

// The issues each merged pull request's review findings went on. When the follow-ups could not be read, that is
// said in their place.
function FollowUps({ items, unread }: { items: FollowUp[]; unread: string }) {
  return (
    <Stack gap="xs" data-testid="whats-left-follow-ups">
      <Heading>Follow-ups from reviews</Heading>
      {unread && <div data-testid="follow-ups-unread"><Said raw={unread} /></div>}
      {items.map((item) => <FollowUpItem key={item.ref} item={item} />)}
      {!items.length && !unread && <Text size="sm" c="dimmed">Muxxy has filed no follow-ups from this goal's reviews.</Text>}
    </Stack>
  );
}

// The issues an ended goal left open, each with why, and the button that closes, as not planned, those it created
// with no pull request open (can_close).
function LeftIssues({ goalId, issues, tracker }: { goalId: string; issues: LeftIssue[]; tracker: string }) {
  // Each issue the last close could not close, with why, as the close answered.
  const [kept, setKept] = useState<string[]>([]);
  const closable = issues.filter((issue) => issue.can_close);
  const count = closable.length;
  const many = count !== 1;
  const them = issues.length === 1 ? "it" : "them";
  const every = count === issues.length;
  // Which of them the button closes, in the sentence and on the button.
  const which = every ? them : many ? `the ${count} it created` : "the one it created";
  const label = every ? (many ? `all ${count}` : "it") : which;
  return (
    <Stack gap="xs" data-testid="whats-left-left">
      <Heading>Issues the goal left</Heading>
      <Text size="sm">
        The goal has ended, so nothing will work on {them}. Leave {them} for another goal to take{count > 0 && `, or close ${which} as not planned`}.
      </Text>
      <List size="sm" spacing={4}>
        {issues.map((issue) => (
          <List.Item key={issue.ref} data-testid="left-issue">
            {issue.title} <IssueLink issueRef={issue.ref} mono />
            {issue.why && (
              <Text size="xs" c="dimmed" data-testid="left-issue-why">
                <Said served={issue.why} inline />
                {issue.suggested === "close" && issue.can_close && " Muxxy suggests closing it."}
              </Text>
            )}
          </List.Item>
        ))}
      </List>
      {kept.length > 0 && (
        <Text size="sm" c="red" role="alert" data-testid="left-issues-kept">
          {kept.length === 1 ? "One could not be closed" : `${kept.length} could not be closed`}: {kept.join("; ")}
        </Text>
      )}
      {count > 0 && (
        <Group>
          <ConfirmButton
            color="yellow"
            variant="filled"
            size="sm"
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
// looks like. The button starts the goal; one already started shows its goal.
function Suggestion({ step, goalId, onStarted }: { step: NextStep; goalId: string; onStarted: (goalId: string) => void }) {
  return (
    <Paper withBorder p="sm" radius="md" data-testid="suggestion">
      <Group justify="space-between" align="flex-start" wrap="wrap" gap="sm">
        <Stack gap={4} style={{ flex: "1 1 320px" }}>
          <Text fw={650}>{step.title}</Text>
          <div><Said raw={step.why} /></div>
          <Text size="sm" c="dimmed" style={{ whiteSpace: "pre-wrap" }} data-testid="suggestion-statement">{step.statement}</Text>
          <Repos repos={step.repos} />
          <DoneLooks checks={step.done ? [step.done] : []} />
        </Stack>
        {step.goal ? (
          <Group gap="xs" wrap="nowrap">
            <Badge variant="light" color="gray">{step.goal.status}</Badge>
            <Anchor component={Link} to={`/goals/${step.goal.id}`} size="sm">Open the goal started from this</Anchor>
          </Group>
        ) : (
          // Busy until every page counting what needs the operator shows the new goal's plan, then on to the goal.
          <CommandButton
            command={GOAL.next_step}
            given={{ goal: goalId, step: step.id }}
            size="sm"
            color="teal"
            doing="Starting…"
            rightSection={<IconArrowRight size={16} />}
            onDone={(started) => onStarted(started.goal_id)}
          />
        )}
      </Group>
    </Paper>
  );
}

// What a goal started here is given and may spend, said once for the panel before any button is pressed.
function StartCost({ read, autonomy }: { read: NextStepsRead; autonomy: Autonomy }) {
  const planning = read.planning_usd ? `Muxxy plans it first, and planning may spend up to ${usd(read.planning_usd)}.` : "Muxxy plans it first, which costs money.";
  const after = approvesItself(autonomy) ? `At ${AUTONOMY[autonomy].label} it approves the plan itself and starts the tasks.` : "No task runs until you approve the plan.";
  return (
    <Text size="sm" c="dimmed" data-testid="whats-left-cost">
      A goal you start here uses this goal's repos and settings, with a budget of {usd(read.budget_usd)}. {planning} {after}
    </Text>
  );
}

// What a goal leaves for later, at the head of its page under its update: its follow-ups from reviews, the issues
// it left (an ended goal's only) and the planner's suggestions. The first two come from Muxxy's records with every
// read; only the suggestions wait for the model. ended: the goal is met or canceled, so its suggestions are asked
// for, and written, as the page opens. A running goal shows what is stored and writes none until the operator asks:
// its work is not done, and each writing is a model call. planning: the goal's plan is not approved yet, so there
// is nothing to suggest: only where the goal came from and its follow-ups are said. autonomy: this goal's level,
// which a goal started here takes with its other settings. tracker: the goal's tracker, by name.
export function WhatsLeft({ goalId, ended, planning = false, autonomy = "standard", tracker }: { goalId: string; ended: boolean; planning?: boolean; autonomy?: Autonomy; tracker: string }) {
  const [asked, setAsked] = useState(false);
  const navigate = useNavigate();
  const writes = ended || asked;
  // Read through the store, again whenever the goal changes, its suggestions' writing and its follow-ups included.
  const stored = useData(api.nextSteps(goalId, writes));
  // A writing that fails sends no change of the goal: suggestions being written are read on a pace until they are there.
  const writing = beingWritten(stored);
  useData(writing ? api.nextSteps(goalId, writes, true) : null);
  const read = stored.data;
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
  const ask = !ended && !asked && !!read?.enabled && (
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
  const startable = !planning && (steps.some((step) => !step.goal) || followUps.some((item) => item.can_start) || left.some((issue) => issue.can_start));

  return (
    <Paper withBorder p="lg" mb="md" radius="md" data-testid="whats-left" style={{ borderLeft: "5px solid var(--mantine-color-teal-6)" }}>
      <Group justify="space-between" align="flex-start" wrap="nowrap">
        <Group gap="sm" wrap="nowrap" align="flex-start">
          <VoiceMark who="planner" size={38} />
          <Stack gap={2}>
            <Text size="xs" tt="uppercase" fw={700} c="teal" style={{ letterSpacing: 0.4 }}>What's left</Text>
            <Text size="lg" fw={650} lh={1.3}>The work this goal leaves, and what I would do next.</Text>
          </Stack>
        </Group>
        {ended && (
          <Button component={Link} to={followOnAddress(goalId)} size="xs" variant="default" color="teal" style={{ flexShrink: 0 }} leftSection={<IconPlus size={14} />}>
            Add follow-on goal
          </Button>
        )}
      </Group>
      <Stack gap="md" pl={50} mt="xs">
        {continues}
        {error && <ReadFailed what="what this goal leaves" error={error} more={stored.more} />}
        {read && <FollowUps items={followUps} unread={unread} />}
        {left.length > 0 && <LeftIssues goalId={goalId} issues={left} tracker={tracker} />}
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
            {read.stale && read.why && <div data-testid="suggestions-stale"><Text size="sm" c="dimmed" span>These are from before the goal's latest changes: </Text><Said raw={read.why} /></div>}
            {none && <div data-testid="suggestions-why"><Text size="sm" c="dimmed" span>No suggestions to show yet: </Text><Said raw={none} /></div>}
            {steps.map((step) => <Suggestion key={step.id} step={step} goalId={goalId} onStarted={(id) => navigate(`/goals/${id}`)} />)}
            {!steps.length && !writing && !none && (written || !ended) && (
              <Text size="sm" data-testid="suggestions-none">
                {written ? "I found nothing more to suggest from this goal's records." : "When this goal ends, I'll suggest what to do next."}
              </Text>
            )}
          </Stack>
        )}
        {read && startable && <StartCost read={read} autonomy={autonomy} />}
      </Stack>
    </Paper>
  );
}
