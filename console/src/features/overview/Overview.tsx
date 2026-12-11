import { Narrative } from "../narratives/Narrative";
import { useRef } from "react";
import { TaskName } from "../../components/TaskName";
import { Link } from "react-router-dom";
import { Badge, Button, Group, Paper, Stack, Text } from "@mantine/core";
import { VoiceMark } from "../../components/Voice";
import { api } from "../../api";
import { ReviewsInProgress } from "../tasks/reviewing";
import { ResumeBudget, budgetOf, spentOf } from "../goals/budget";
import { WaitsOnOutside } from "../../components/Outside";
import { Empty, ErrorAlert, IssueLink, PageHeader, PrLink, SectionTitle, TitleLink, when, usePageTitle } from "../../components/ui";
import { FAILED_NEEDS, FailureGroups, groupFailures } from "../tasks/FailureGroups";
import { RetryAll, retryAllPlan } from "../tasks/Remedies";
import { AwayNeedButton, StopWatching, raisesGoalBudget } from "../goals/needActions";
import { needsYouNote, useNeedsYou, type NeedsYouItem } from "./needsYou";
import { WorkReport } from "./WorkReport";
import { GettingStarted } from "./GettingStarted";
import { SupervisorHealth } from "./SupervisorHealth";
import { ReadFailed } from "../../components/ReadFailed";
import { Said } from "../../components/Said";
import { StatGrid, StatTile } from "../../components/StatTile";
import { Refreshing } from "../../components/Refreshing";
import { useData } from "../../data";

// A goal that is open: taking in issues, planning them, or waiting on someone. The same list the Goals page's
// Open filter uses.
const OPEN_GOALS = ["planning", "active", "paused", "stalled", "budget_exhausted"];

export function Overview() {
  usePageTitle("Overview");
  // What needs the operator: the one list, which the header's inbox counts too (needsYou.ts). Each button that
  // acts on a need says what its send changes, so the list reads again by itself.
  const { items, waiting, error } = useNeedsYou();
  // The counts, each read as one row and the total: the store reads them again when the work changes.
  const goals = useData(api.goals(OPEN_GOALS, 0, 1));
  // Running counts work an agent is doing now: a task held for a budget or a review is the Needs list's, not this
  // tile's, so each task counts once.
  const running = useData(api.tasks({ stages: ["running"], waiting: false }, 0, 1));
  const queued = useData(api.tasks({ statuses: ["queued", "blocked"] }, 0, 1));
  const total = { goals: goals.data?.total ?? null, running: running.data?.total ?? null, queued: queued.data?.total ?? null };

  const needsYou = useRef<HTMLDivElement | null>(null);
  const count = items?.length ?? null;
  // The failed and unresolved tasks by what went wrong, so the same failure is said, and fixed, once. The
  // rest of the list follows, each item once.
  // Which those are is the list's to say: a need that asks for a retry, or for a decision on a review.
  const broken = (items ?? []).filter((i) => i.task && FAILED_NEEDS.includes(i.need.action ?? ""));
  const failed = groupFailures(
    broken.map(({ task }) => ({ key: task!.id, name: task!.title, taskId: task!.id, issueRef: task!.external_ref, diagnosis: task!.standing?.diagnosis, retry: true, task })),
  );
  const rest = (items ?? []).filter((i) => !broken.includes(i));

  return (
    <>
      <PageHeader title="Overview" actions={<Refreshing on={goals.refreshing || running.refreshing || queued.refreshing} />} />

      <WorkReport />
      <Narrative title="Narrative of the running goals" path="/v1/overview/narrative" />
      <GettingStarted />
      <StatGrid least="13rem">
        <StatTile label="Needs you" value={count} link={count ? "See what to do" : undefined} alert={!!count}
          onClick={count ? () => needsYou.current?.scrollIntoView({ behavior: "smooth", block: "start" }) : undefined}
          note={needsYouNote(items)} />
        <StatTile label="Running" value={total.running} to={total.running ? "/tasks?view=tiles" : undefined} link={total.running ? "Watch them" : undefined}
          note={total.running === null ? "" : total.running ? "Tasks whose agent is writing the change, before a pull request." : "No task is running. A task starts when a goal has an open issue and Muxxy has room to run it."} />
        <StatTile label="Queued or blocked" value={total.queued} to="/tasks?show=waiting" link="See what each is waiting for"
          note={total.queued === null ? "" : total.queued ? "Tasks that have not started. Each one says what it is waiting for." : "No task is waiting to start."} />
        <StatTile label="Open goals" value={total.goals} to="/goals?show=open" link="All goals"
          note={total.goals === null ? "" : total.goals ? "Goals that are not finished yet." : "No goal is open. Create one to start."} />
      </StatGrid>

      <div ref={needsYou} />
      <SectionTitle><Group gap="xs" wrap="nowrap"><VoiceMark who="manager" size={24} />Needs you</Group></SectionTitle>
      <SupervisorHealth />
      {error && (
        <ErrorAlert
          error={`Could not read what needs you: ${error}`}
          remedy={<Text size="xs">It tries again in 30 seconds. Until then, what shows below may be out of date.</Text>}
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
            <Badge color="red" variant="light" tt="none" miw="max-content">{item.action}</Badge>
            <TitleLink to={item.to} title={item.title} id={(task ?? goal)?.id ?? ""} />
          </Group>
          <div><Said served={item.need.said ?? item.said} raw={item.need.said ? undefined : item.detail} /></div>
          <Group gap="md">
            {task && <IssueLink issueRef={task.external_ref} />}
            {task?.pr_url && <PrLink url={task.pr_url} />}
            {goal && budgetOf(goal).words && <Text size="sm" c="dimmed">Spent ${spentOf(goal).toFixed(2)} of ${Number(goal.max_usd).toFixed(2)}: {budgetOf(goal).words}</Text>}
            {item.since && <Text size="xs" c="dimmed">Waiting on you since {when(item.since)}</Text>}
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

// Today's spend across every goal, and the five tasks that cost the most today, from today's attempts.
export function TodaySpend() {
  // A finished attempt is a change to spend: read again only then, since a change to any task would read 2000 events.
  const { data: attempts, error: failed } = useData(api.recentEvents(["attempt_finished"], 2000, undefined, ["spend"]));
  if (failed && !attempts) return <ReadFailed what="today's spend" error={failed} />;
  if (!attempts) return null;
  const today = new Date().toISOString().slice(0, 10);
  const byTask: Record<string, number> = {};
  for (const e of attempts) {
    if (!e.time_utc.startsWith(today) || !e.task_id) continue;
    byTask[e.task_id] = (byTask[e.task_id] ?? 0) + (Number(e.payload.spent_usd) || 0);
  }
  const total = Object.values(byTask).reduce((a, b) => a + b, 0);
  const top = Object.entries(byTask).sort((a, b) => b[1] - a[1]).slice(0, 5);
  return (
    <Paper p="md" mb="lg" withBorder data-testid="today-spend">
      <Group justify="space-between" align="flex-start" wrap="wrap">
        <div>
          <Text size="xs" c="dimmed" tt="uppercase" fw={600}>Spent today</Text>
          <Text size="xl" fw={700}>${total.toFixed(2)}</Text>
        </div>
        {top.length > 0 && (
          <Stack gap={2}>
            <Text size="xs" c="dimmed">Most expensive tasks today</Text>
            {top.map(([id, usd]) => (
              <Group key={id} gap="xs">
                <TaskName id={id} size="xs" />
                <Text size="xs">${usd.toFixed(2)}</Text>
              </Group>
            ))}
            <Text size="xs" fw={650} pt={2} style={{ borderTop: "1px solid var(--mantine-color-default-border)" }} data-testid="today-top-total">
              Total of these {top.length}: ${top.reduce((all, [, usd]) => all + usd, 0).toFixed(2)}
            </Text>
          </Stack>
        )}
      </Group>
    </Paper>
  );
}
