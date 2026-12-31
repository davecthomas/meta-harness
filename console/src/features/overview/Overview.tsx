import { useEffect, useRef } from "react";
import { TaskName } from "../../components/TaskName";
import { Link, useLocation } from "react-router-dom";
import { Anchor, Badge, Button, Grid, Group, Paper, Stack, Text } from "@mantine/core";
import { VoiceMark } from "../../components/Voice";
import { api, goalTitle } from "../../api";
import { useOpenGoals } from "../goals/openGoals";
import { GoalStatusLine } from "../goals/GoalStanding";
import { ResumeBudget, budgetOf, spentOf } from "../goals/budget";
import { NoticesFor } from "../../components/NoticesFor";
import { WaitsOnOutside } from "../../components/Outside";
import { Empty, ErrorAlert, IssueLink, PageHeader, PrLink, SectionTitle, TitleLink, usePageTitle } from "../../components/ui";
import { FAILED_NEEDS, FailureGroups, groupFailures } from "../tasks/FailureGroups";
import { RetryAll, retryAllPlan } from "../tasks/Remedies";
import { AwayNeedButton, StopWatching, raisesGoalBudget } from "../goals/needActions";
import { buttonOpensItsPage } from "../goals/needCommands";
import { needsYouNote, useNeedsYou, type NeedsYouItem } from "./needsYou";
import { Activity } from "./Activity";
import { ActiveUsers } from "./ActiveUsers";
import { AskWork } from "./AskWork";
import { GettingStarted } from "./GettingStarted";
import { SupervisorHealth } from "./SupervisorHealth";
import { openText, ReadFailed } from "../../components/ReadFailed";
import { Said } from "../../components/Said";
import { READS_AGAIN, useData } from "../../data";
import { date, dateTimeWithZone, money, number } from "../../display";
import { NEEDS_YOU_ADDRESS, NEEDS_YOU_ID } from "./address";

export function Overview() {
  usePageTitle("Overview");
  return (
    <>
      <PageHeader title="Overview" actions={<AskWork />} />
      <GettingStarted />
      <Stack gap="xl">
        <Paper withBorder p="md">
          <Group justify="space-between" align="flex-start" gap="lg">
            <CurrentNeeds />
            <TodaySpend />
          </Group>
        </Paper>
        <Grid>
          <Grid.Col span={{ base: 12, md: 4 }}><OpenGoals /></Grid.Col>
          <Grid.Col span={{ base: 12, md: 8 }}><Activity /></Grid.Col>
        </Grid>
        <ActiveUsers />
      </Stack>
    </>
  );
}

function OpenGoals() {
  const { goals, error, more } = useOpenGoals();
  return (
    <section>
      <SectionTitle right={<Anchor component={Link} to="/goals?show=open" size="sm">All open goals</Anchor>}>
        Open goals{goals && ` · ${number(goals.length)}`}
      </SectionTitle>
      {error && <ReadFailed what="open goals" error={error} more={more} stale={!!goals} />}
      {!goals && !error && <Text size="sm" c="dimmed">Loading…</Text>}
      {goals && !goals.length && !error && <Empty>No open goals.</Empty>}
      {goals?.map((goal) => (
        <Stack key={goal.id} gap={4} py="sm" style={{ borderBottom: "1px solid var(--mantine-color-default-border)", overflowWrap: "anywhere" }}>
          <Anchor component={Link} to={`/goals/${goal.id}`} size="sm" fw={500}>{goalTitle(goal)}</Anchor>
          <GoalStatusLine goal={goal} />
        </Stack>
      ))}
    </section>
  );
}

function CurrentNeeds() {
  // What needs the operator: the one list, which the header's inbox counts too (needsYou.ts). Each button that
  // acts on a need says what its send changes, so the list reads again by itself.
  const { items, waiting, error, more } = useNeedsYou();

  const section = useRef<HTMLDivElement | null>(null);
  const location = useLocation();
  // The address key already acted on, so a list that reads again does not pull focus a second time.
  const handled = useRef<string | null>(null);
  const count = items?.length ?? null;
  // The failed and unresolved tasks by what went wrong, so the same failure is said, and fixed, once. The
  // rest of the list follows, each item once.
  // Which those are is the list's to say: a need that asks for a retry, or for a decision on a review.
  const failed = groupFailures(
    (items ?? []).flatMap(({ task, need }) => task && FAILED_NEEDS.includes(need.action ?? "")
      ? [{ key: need.key, name: task.title, taskId: task.id, issueRef: task.external_ref, diagnosis: task.standing?.diagnosis, retry: true, task }]
      : []),
  );
  // A task without a diagnosis has no group. Keep its request and buttons in the ordinary list.
  const grouped = new Set(failed.flatMap((group) => group.items.map((item) => item.key)));
  const rest = (items ?? []).filter((item) => !grouped.has(item.need.key));

  // Arriving at #needs-you, each time (a second press has a new key): focus the first item and mark it briefly.
  // It waits for the list to load.
  const arrived = location.hash === `#${NEEDS_YOU_ID}`;
  const loaded = items !== null;
  useEffect(() => {
    if (!arrived || !loaded || handled.current === location.key) return;
    handled.current = location.key;
    const first = section.current?.querySelector<HTMLElement>('[data-testid^="failure-"], [data-testid="needs-you-list"] > *');
    if (!first) return;
    first.tabIndex = -1;
    first.focus({ preventScroll: true });
    const reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
    first.scrollIntoView?.({ behavior: reduced ? "auto" : "smooth", block: "nearest" });
    // An outline takes no room, so the layout stays still. With reduced motion it appears and goes with no fade.
    const before = { outline: first.style.outline, offset: first.style.outlineOffset, transition: first.style.transition };
    first.style.outlineOffset = "2px";
    first.style.transition = reduced ? "none" : "outline-color 600ms";
    first.style.outline = "2px solid var(--mantine-color-blue-6)";
    const timer = setTimeout(() => {
      first.style.outline = before.outline;
      first.style.outlineOffset = before.offset;
      first.style.transition = before.transition;
    }, 1800);
    return () => clearTimeout(timer);
  }, [arrived, loaded, location.key]);

  return (
    <div id={NEEDS_YOU_ID} ref={section} style={{ flex: "1 1 26rem", minWidth: 0, scrollMarginTop: "var(--mantine-spacing-md)" }}>
      <SectionTitle right={!!count && <Anchor component={Link} to={NEEDS_YOU_ADDRESS} size="sm" aria-label={`Needs you: ${number(count)}. See what to do`}>{needsYouNote(items)}</Anchor>}>
        <Group gap="xs" wrap="nowrap"><VoiceMark who="manager" size={24} />Needs you</Group>
      </SectionTitle>
      <SupervisorHealth />
      {error && (
        <ErrorAlert
          error={`Could not read what needs you: ${openText(error)}.`}
          more={more}
          next={`${READS_AGAIN} Until then, what shows below may be out of date.`}
        />
      )}
      {failed.length > 0 && (
        <Paper withBorder p="md" mb="md" data-testid="needs-you-failures" style={{ borderColor: "var(--mantine-color-red-6)" }}>
          <Group justify="flex-end" mb="sm"><RetryAll plan={retryAllPlan(failed)} /></Group>
          <FailureGroups groups={failed} />
        </Paper>
      )}
      {rest.length > 0 && (
        <Stack gap="xs" mb="lg" data-testid="needs-you-list">
          {rest.map((item) => <NeedsYouRow key={item.key} item={item} />)}
        </Stack>
      )}
      {items !== null && items.length === 0 && !error && (
        <Text size="sm" c="dimmed">{needsYouNote(items)}</Text>
      )}
      {items === null && !error && <Text size="sm" c="dimmed" mb="lg">Loading…</Text>}
      <NoticesFor all="mine" />
      {/* What an outside system holds, apart from what needs the operator: each says what it waits on. */}
      {waiting.length > 0 && (
        <Stack gap="xs" mb="lg" data-testid="needs-you-waiting">
          {waiting.map((item) => (
            <Paper key={item.key} p="sm" data-testid={`waiting-${item.key}`}>
              <Group gap="xs" wrap="wrap">
                <TitleLink to={item.to} title={item.title} id={(item.task ?? item.goal)?.id ?? ""} />
                <WaitsOnOutside system={item.system!} />
              </Group>
            </Paper>
          ))}
        </Stack>
      )}

    </div>
  );
}

// One thing that needs the operator: what it asks for, what it is about, why, and the action where there is one
// to take from here.
function NeedsYouRow({ item }: { item: NeedsYouItem }) {
  const { goal, task } = item;
  // The goal's budget is what the need asks to raise, or what the task's own request names (budget_request).
  const raisesGoal = raisesGoalBudget(item.need.action) || (task?.budget_request?.for === "goal" && !!task.goal_id);
  return (
    <Paper p="sm" data-testid={`needs-you-${item.key}`}>
      <Group justify="space-between" align="flex-start" wrap="wrap" gap="sm">
        <Stack gap={2} style={{ flex: "1 1 420px", minWidth: 0 }}>
          <Group gap="xs" wrap="wrap">
            <Badge color="red" variant="light" tt="none">{item.action}</Badge>
            <TitleLink to={item.to} title={item.title} id={(task ?? goal)?.id ?? ""} />
          </Group>
          <div><Said served={item.need.said ?? item.said} raw={item.need.said ? undefined : item.detail} /></div>
          <Group gap="md">
            {task && <IssueLink issueRef={task.external_ref} />}
            {task?.pr_url && <PrLink url={task.pr_url} />}
            {goal && budgetOf(goal).words && <Text size="sm" c="dimmed">Spent {money(spentOf(goal))} of {money(goal.max_usd)}: {budgetOf(goal).words}</Text>}
            {item.since && <Text size="xs" c="dimmed">Waiting on you since {dateTimeWithZone(item.since)}</Text>}
          </Group>
        </Stack>
        <Group gap="xs">
          {raisesGoal && <ResumeBudget goalId={goal?.id ?? task?.goal_id ?? item.need.goal_id} goal={goal} size="xs" variant="light" />}
          {/* A watching goal its month's budget stopped may stop watching instead, as the need's own button offers. */}
          {item.need.action === "raise_or_stop_watching" && <StopWatching goalId={item.need.goal_id} onDone={() => undefined} />}
          {/* The same action as in the Inbox. */}
          {!raisesGoal && <AwayNeedButton need={item.need} onDone={() => undefined} />}
          {!buttonOpensItsPage(item) && <Button component={Link} to={item.to} size="xs" variant="default">Open</Button>}
        </Group>
      </Group>
    </Paper>
  );
}

// Task spend has its own UTC day, independent of the feed's rolling window.
export function TodaySpend() {
  const { data: today, error: failed, more } = useData(api.spendToday());
  const top = today?.top ?? [];
  return (
    <Stack gap={4} data-testid="today-spend" style={{ minWidth: 0 }}>
        {failed && <ReadFailed what="today's spend" error={failed} more={more} stale={!!today} />}
        {today && <>
          <Text size="lg" fw={600}>{money(today.spent_usd)} USD</Text>
          <Text size="xs" c="dimmed">Task spend today · {date(today.day)} UTC</Text>
        </>}
        {top.length > 0 && (
          <details>
            <summary style={{ cursor: "pointer", fontSize: "var(--mantine-font-size-xs)" }}>Most expensive tasks today</summary>
            <Stack gap={2} mt="xs">
            {top.map(({ task_id, spent_usd }) => (
              <Group key={task_id} gap="xs">
                <TaskName id={task_id} size="xs" />
                <Text size="xs">{money(spent_usd)}</Text>
              </Group>
            ))}
            {today?.top_usd != null && <Text size="xs" fw={650} pt={2} style={{ borderTop: "1px solid var(--mantine-color-default-border)" }} data-testid="today-top-total">
              Total of these {number(top.length)}: {money(today.top_usd)}
            </Text>}
            </Stack>
          </details>
        )}
    </Stack>
  );
}
