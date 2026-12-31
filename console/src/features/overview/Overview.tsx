import { Narrative } from "../narratives/Narrative";
import { useEffect, useRef } from "react";
import { TaskName } from "../../components/TaskName";
import { Link, useLocation } from "react-router-dom";
import { Badge, Button, Group, Paper, Stack, Text } from "@mantine/core";
import { VoiceMark } from "../../components/Voice";
import { api } from "../../api";
import { ReviewsInProgress } from "../tasks/reviewing";
import { ResumeBudget, budgetOf, spentOf } from "../goals/budget";
import { NoticesFor } from "../../components/NoticesFor";
import { WaitsOnOutside } from "../../components/Outside";
import { Empty, ErrorAlert, IssueLink, PageHeader, PrLink, SectionTitle, TitleLink, usePageTitle } from "../../components/ui";
import { FAILED_NEEDS, FailureGroups, groupFailures } from "../tasks/FailureGroups";
import { RetryAll, retryAllPlan } from "../tasks/Remedies";
import { AwayNeedButton, StopWatching, raisesGoalBudget } from "../goals/needActions";
import { needsYouNote, useNeedsYou, type NeedsYouItem } from "./needsYou";
import { WorkReport } from "./WorkReport";
import { GettingStarted } from "./GettingStarted";
import { SupervisorHealth } from "./SupervisorHealth";
import { openText, ReadFailed } from "../../components/ReadFailed";
import { Said } from "../../components/Said";
import { StatGrid, StatTile } from "../../components/StatTile";
import { Refreshing } from "../../components/Refreshing";
import { READS_AGAIN, useData } from "../../data";
import { dateTimeWithZone, money } from "../../display";
import { NEEDS_YOU_ADDRESS, NEEDS_YOU_ID } from "./address";

export function Overview() {
  usePageTitle("Overview");
  // What needs the operator: the one list, which the header's inbox counts too (needsYou.ts). Each button that
  // acts on a need says what its send changes, so the list reads again by itself.
  const { items, waiting, error, more } = useNeedsYou();
  // The counts: the open goals are the one read every part that shows them shares, and each count of tasks is read
  // as one row and the total. The store reads them again when the work changes.
  const goals = useData(api.openGoals());
  // Running counts work an agent is doing now: a task held for a budget or a review is the Needs list's, not this
  // tile's, so each task counts once.
  const running = useData(api.tasks({ stages: ["running"], waiting: false }, 0, 1));
  const queued = useData(api.tasks({ statuses: ["queued", "blocked"] }, 0, 1));
  const total = { goals: goals.data?.total ?? null, running: running.data?.total ?? null, queued: queued.data?.total ?? null };

  const section = useRef<HTMLDivElement | null>(null);
  const location = useLocation();
  // The address key already acted on, so a list that reads again does not pull focus a second time.
  const handled = useRef<string | null>(null);
  const count = items?.length ?? null;
  // The failed and unresolved tasks by what went wrong, so the same failure is said, and fixed, once. The
  // rest of the list follows, each item once.
  // Which those are is the list's to say: a need that asks for a retry, or for a decision on a review.
  const broken = (items ?? []).filter((i) => i.task && FAILED_NEEDS.includes(i.need.action ?? ""));
  const failed = groupFailures(
    broken.map(({ task }) => ({ key: task!.id, name: task!.title, taskId: task!.id, issueRef: task!.external_ref, diagnosis: task!.standing?.diagnosis, retry: true, task })),
  );
  const rest = (items ?? []).filter((i) => !broken.includes(i));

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
    <>
      <PageHeader title="Overview" actions={<Refreshing on={goals.refreshing || running.refreshing || queued.refreshing} />} />

      <WorkReport />
      <Narrative title="Narrative of the running goals" />
      <GettingStarted />
      <StatGrid least="13rem">
        <StatTile label="Needs you" value={count} to={count ? NEEDS_YOU_ADDRESS : undefined} link={count ? "See what to do" : undefined} alert={!!count}
          note={error ? "The list may be out of date." : needsYouNote(items)} />
        <StatTile label="Running" value={total.running} to={total.running ? "/tasks?view=tiles" : undefined} link={total.running ? "Watch them" : undefined}
          note={total.running === null ? "" : total.running ? "Tasks whose agent is writing the change, before a pull request." : "No task is running. A task starts when a goal has an open issue and Muxxy has room to run it."} />
        <StatTile label="Queued or blocked" value={total.queued} to="/tasks?show=waiting" link="See what each is waiting for"
          note={total.queued === null ? "" : total.queued ? "Tasks that have not started. Each one says what it is waiting for." : "No task is waiting to start."} />
        <StatTile label="Open goals" value={total.goals} to="/goals?show=open" link="All goals"
          note={total.goals === null ? "" : total.goals ? "Goals that are not finished yet." : "No goal is open. Create one to start."} />
      </StatGrid>

      <div id={NEEDS_YOU_ID} ref={section} style={{ scrollMarginTop: "var(--mantine-spacing-md)" }}>
      <SectionTitle><Group gap="xs" wrap="nowrap"><VoiceMark who="manager" size={24} />Needs you</Group></SectionTitle>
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
        <Empty>Nothing needs you. A task shows here when it is ready to merge, fails, or waits for a decision. A goal shows when it goes over its budget or stops making progress.</Empty>
      )}
      {items === null && !error && <Text size="sm" c="dimmed" mb="lg">Loading…</Text>}
      </div>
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

      <ReviewsInProgress />
      <TodaySpend />
    </>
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
          {/* The button that does what the need asks: the same one the report's row and the goal's page show. */}
          {!raisesGoal && <AwayNeedButton need={item.need} onDone={() => undefined} />}
          <Button component={Link} to={item.to} size="xs" variant="default">Open</Button>
        </Group>
      </Group>
    </Paper>
  );
}

// Today's spend across every task, and the five tasks that cost the most today: the planner's one figure, which its
// report's facts carry too (overview.py `tasks_spent_today`).
export function TodaySpend() {
  const { data: today, error: failed, more } = useData(api.spendToday());
  if (failed && !today) return <ReadFailed what="today's spend" error={failed} more={more} />;
  if (!today) return null;
  const top = today.top;
  return (
    <Paper p="md" mb="lg" withBorder data-testid="today-spend">
      <Group justify="space-between" align="flex-start" wrap="wrap">
        <div>
          <Text size="xs" c="dimmed" tt="uppercase" fw={600}>Spent today</Text>
          <Text size="xl" fw={700}>{money(today.spent_usd)}</Text>
        </div>
        {top.length > 0 && (
          <Stack gap={2}>
            <Text size="xs" c="dimmed">Most expensive tasks today</Text>
            {top.map(({ task_id, spent_usd }) => (
              <Group key={task_id} gap="xs">
                <TaskName id={task_id} size="xs" />
                <Text size="xs">{money(spent_usd)}</Text>
              </Group>
            ))}
            <Text size="xs" fw={650} pt={2} style={{ borderTop: "1px solid var(--mantine-color-default-border)" }} data-testid="today-top-total">
              Total of these {top.length}: {money(top.reduce((all, { spent_usd }) => all + Number(spent_usd), 0))}
            </Text>
          </Stack>
        )}
      </Group>
    </Paper>
  );
}
