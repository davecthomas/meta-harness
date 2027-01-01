import { useEffect, useRef, useState } from "react";
import { TIPS } from "../help/tips";
import { CopyId, taskName } from "../../components/TaskName";
import { Link } from "react-router-dom";
import { useLocation, useParams, useSearchParams } from "react-router-dom";
import { Anchor, Badge, Box, Button, Center, Code, Group, Loader, Paper, SegmentedControl, Stack, Text } from "@mantine/core";
import { IconX } from "@tabler/icons-react";
import { api, goalTitle, type Task } from "../../api";
import { buttonLabel, described } from "../../commands";
import { TASK } from "./taskCommands";
import { Checks, checksLabel, useChecks } from "./Checks";
import { Reviews } from "./Reviews";
import { SpendReport } from "./SpendReport";
import { BudgetHold } from "./BudgetHold";
import { WorkflowApproval } from "./WorkflowApproval";
import { WaitingToStart } from "./WaitingToStart";
import { ReviewBanner } from "./reviewing";
import { OperatorReview } from "./OperatorReview";
import { ChangeApproval } from "./ChangeApproval";
import { TaskActions } from "./TaskActions";
import { cancelOnTop, TaskManagerPanel } from "./TaskManagerPanel";
import { TaskFailure, TITLES } from "./TaskFailure";
import { Lanes } from "./LaneView";
import { shared } from "./lanes";
import { NowLine, TaskPath, waitsForChecks, type Opening } from "./TaskPath";
import { Plan } from "./Plan";
import { SavedPlan, savesPlan } from "./PlanningBoard";
import { useTaskQuery, type Asks } from "./taskAddress";
import { useFolds } from "./useFolds";
import { rowSays, useIssuePage } from "./useIssuePage";
import { SteerBox, steerable } from "./SteerBox";
import { CompareAttempts, RunAttempts } from "./Attempts";
import { Changes } from "./Changes";
import { OpeningSummaryBadge, PullSummaries } from "./PullSummaries";
import { provenanceFacts } from "./Provenance";
import { taskTimeFacts } from "./TaskTimes";
import { SpendLine, spendOf } from "./Spend";
import { RunProvenance } from "./RunProvenance";
import { headed } from "../../terminal";
import { Terminal } from "../../components/Terminal";
import { SideScroll } from "../../components/SideScroll";
import { ErrorAlert, Facts, IssueLink, PageHeader, PrLink, SectionTitle, StatusBadge, usePageTitle } from "../../components/ui";
import { statusLabel } from "../../components/status";
import { sayServed } from "../../said";
import { NoticesFor } from "../../components/NoticesFor";
import { heldBy, WaitsOnOutside } from "../../components/Outside";
import { statusOf, useNeededTasks } from "./shownStatus";
import { NoSuchRecord, readNotFound } from "../../components/NoSuchRecord";
import { ReadFailed } from "../../components/ReadFailed";
import { ConfirmButton } from "../../components/ConfirmButton";
import { Refreshing } from "../../components/Refreshing";
import { fresh, useData } from "../../data";
import { Holds, Offered } from "../../access";
import { TASK_TABS, type TaskTab } from "./tabs";
import { ISSUE_PARAM } from "../goals/issueAddress";
import { Said } from "../../components/Said";
import type { LaneRun } from "./api";

// The Task Manager or the planner has the task: its card says what there is to say, with no failure box.
const ownedByManager = (task: Task) => task.standing?.owner === "supervisor" || task.standing?.owner === "planner";

export type Tab = TaskTab["id"];

// Whether the page shows a tab: Attempts only once the task has several, and Changes, Checks and Reviews only with a pull request.
function shownTab(id: Tab, several: boolean, pullRequest: boolean): boolean {
  if (id === "attempts") return several;
  return !["changes", "checks", "reviews"].includes(id) || pullRequest;
}

const DETAILS_KEY = "mh.task.details";

// The tab a task page URL shows: the one it names, else the Terminal when it names a run, else the Timeline.
export function tabOf(params: URLSearchParams): Tab {
  const named = params.get("tab");
  if (named && TASK_TABS.some((t) => t.id === named)) return named as Tab;
  return params.get("run") ? "terminal" : "timeline";
}

const STREAM_COLORS: Record<string, string> = { live: "teal", connecting: "yellow", reconnecting: "orange", idle: "gray" };

export const PLANNER_TASK = "Planner task";
export const PLAN_REVIEW_TASK = "Plan review task";

// What the page calls each of its tasks, where it shows several: a planning run, the review of its plan, or the build.
const RUN_NAMES: Record<LaneRun["kind"], string> = { plan: "Planning run", plan_review: "Plan review" };

// A task's page, opened again for each task and each issue an address names.
export function TaskPage() {
  const { taskId = "" } = useParams();
  const issue = useSearchParams()[0].get(ISSUE_PARAM);
  return <OneTaskPage key={`${taskId} ${issue ?? ""}`} taskId={taskId} issue={issue} />;
}

// One task: its facts, cancel, and its run as a live terminal. The terminal opens at the newest events and loads older
// ones as you scroll up. For an issue a planning run planned, the page is the issue's: its planning runs and its build,
// each in its lane (useIssuePage.ts). It then follows the task in the last lane: the status, the banners, the moves and
// the steering are that task's (`task`). The repo, the pull request, the checks, the reviews and the spend are the
// build's whenever there is one (`built`).
function OneTaskPage({ taskId, issue }: { taskId: string; issue: string | null }) {
  const needed = useNeededTasks();
  // Each task's row, read again whenever it changes (data.ts), and the page's own run log of all of them.
  const page = useIssuePage(taskId, issue);
  const { opened, task, log } = page;
  const built = page.build ?? task;
  const folds = useFolds(page.lanes);
  // ?run=<run id> opens on one run's events, as a cell on the activity map links; null shows every run.
  const [params, go] = useTaskQuery();
  const onlyRun = params.get("run");
  // The tab is in the URL (?tab=), so a link can name it and Back returns to the one before. A link to one run
  // (?run=) with no tab opens the Terminal on that run, which is what "Sent to fix run 3" means to show.
  const tab = tabOf(params);
  // A job on the timeline with no log names the row this tab should scroll to once it is showing.
  const [showRow, setShowRow] = useState<string | null>(null);
  // A link that names a tab brings that tab's content into view; choosing a tab on the control itself does not.
  const location = useLocation();
  const tabsTop = useRef<HTMLDivElement>(null);
  const scrolledFor = useRef<string | null>(null);
  const pickedHere = useRef(false);
  const named = params.has("tab") || params.has("run");
  const loaded = task !== null;
  useEffect(() => {
    if (!loaded || scrolledFor.current === location.key) return;
    scrolledFor.current = location.key;
    if (pickedHere.current) {
      pickedHere.current = false;
      return;
    }
    if (named) tabsTop.current?.scrollIntoView({ behavior: "smooth", block: "start" });
  }, [loaded, location.key, named]);
  const setTab = (next: Tab) => {
    pickedHere.current = true;
    const kept: Asks = { tab: next };
    // One run's filter belongs to the views that show runs.
    if (onlyRun && (next === "terminal" || next === "timeline")) kept.run = onlyRun;
    go(kept);
  };
  // The task's review rounds, for the Reviews tab, read once the task has a pull request. A failed read is not
  // "no review yet": the tab says it could not be read.
  const reviews = useData(built?.pr_url ? api.reviews(built.id) : null);
  const rounds = reviews.data;
  const reviewsFailed = reviews.error;
  // The task's goal's name, for the link back to it. Null until read, or when the task has no goal.
  const goal = useData(task?.goal_id ? api.goal(task.goal_id) : null).data;
  const goalName = goal ? goalTitle(goal) : null;
  // The planning run that planned its issue, as the planner's records say (planner/plans.py planned_by).
  const plannedBy = goal?.issues?.find((found) => found.task_id === built?.id)?.planning_run;
  // What the task's runs have spent, as the Task API's spend report counts it: the one figure the header, the
  // Spend tab and the path show. A report that says no total leaves the live sum of the model calls on show.
  const report = useData(api.taskSpend(built?.id ?? taskId)).data;
  const spent = report?.totals?.usd == null ? undefined : Number(report.totals.usd) || 0;
  // Each part of the page reads its own task's events: a run that ends says nothing of the build.
  const events = log.of(task?.id ?? taskId);
  const builtEvents = log.of(built?.id ?? taskId);

  // The code host's checks, read while someone can see them: on the Checks tab, and while the task waits for
  // them, when the timeline's step and the line above the terminal say how they stand. Read again at each step.
  const newestStep = page.stepsOf(task?.id ?? taskId).at(-1);
  const checksRead = useChecks(built?.id ?? taskId, !!built?.pr_url && (tab === "checks" || waitsForChecks(newestStep)), builtEvents.length, tab === "checks" ? params.get("sha") : null, !!built?.ended);
  const checks = checksRead.checks;

  // Whether the task's facts are unfolded: closed unless this browser last left them open.
  const [detailsOpen, setDetailsOpen] = useState(() => {
    try {
      return window.localStorage.getItem(DETAILS_KEY) === "open";
    } catch {
      return false;
    }
  });
  const toggleDetails = () => {
    setDetailsOpen((open) => {
      try {
        window.localStorage.setItem(DETAILS_KEY, open ? "closed" : "open");
      } catch {
        // Without storage the choice lasts for this page only.
      }
      return !open;
    });
  };

  // A goal's planning run, or its plan's review: both are tasks of type plan, told apart by their ref. The page of an
  // issue with a build is called after the issue, whatever it follows.
  const planner = built?.task_type === "plan" ? ((built.external_ref ?? "").startsWith("plan-review") ? PLAN_REVIEW_TASK : PLANNER_TASK) : null;
  // An unknown task's page is NoSuchRecord's, which sets its own title: this page passes no kind, so "Task · Muxxy"
  // does not replace it.
  const missing = !opened.data && readNotFound(opened);
  usePageTitle(built ? planner ?? taskName(built) : null, missing ? undefined : "Task");
  if (missing) return <NoSuchRecord kind="task" id={taskId} />;
  if (!task || !built) return opened.error && !opened.data ? <><PageHeader title="Task" /><ErrorAlert error={opened.error} more={opened.more} /></> : <Center h={240}><Loader /></Center>;
  // A read that failed keeps the task shown, and says why.
  const failed = opened.error ? { error: opened.error, more: opened.more } : log.error;
  const facts = log.facts(built.id);
  const status = log.facts(task.id).status ?? task.status;
  // As every list shows it (shownStatus.ts). The page's event stream can be a moment ahead of the task it last
  // read: until the read catches up, it shows the new status as it is.
  const shown = statusOf(status === task.status ? task : { ...task, status, shown: undefined }, needed);
  const builtStatus = facts.status ?? built.status;
  // While its issue is planned, the page's badge is the one the issue's card has on the Board, and for a card with no
  // status its sentence. An issue its goal does not list yet shows its run's own status.
  const badge = page.reading ? null : page.row ? page.row.shown ?? null : shown;
  const says = page.left ?? (page.row && !page.row.shown ? rowSays(page.row) : null);
  // Only a running task has a run under way; an ended one's output is the record of its runs.
  const running = status === "running";
  // Whether it has ended is the Task API's to say (tasks/store.py), never the page's from the raw status.
  const ended = !!task.ended;
  // Whether a person may stop it is the server's (moves.served). Cancel shows once: up here when no move is
  // recommended, or else among the panel's moves (cancelOnTop).
  const cancellable = cancelOnTop(task);
  // Whether the reader may change the task, as the server serves it (`mine`): a sysadmin reading another user's
  // task may not. Its served moves are then empty, so every move's button is gone, and the controls that are no
  // move (steering, attempts, line comments) read this.
  const changes = task.mine !== false;
  // The outside system the task waits on, when one holds it: its failure and its checks then ask nothing.
  const system = heldBy(task);
  const builtSystem = heldBy(built);
  // What stopping it does, by where it is: said before it is stopped.
  const cancelSays =
    status === "running"
      ? "This stops the agent's run and cancels the task. The changes the run made so far stay in its workspace, and Muxxy does not push them. A pull request that is already open stays open. You can retry the task later."
      : "This cancels the task before it starts. Its issue stays open. You can retry the task later, or remove the issue from its goal.";

  const opening: Opening = {
    onOpenRun: (run) => go({ tab: "terminal", run }),
    onOpenReviews: (round) => go(round !== undefined ? { tab: "reviews", round: String(round) } : { tab: "reviews" }),
    onOpenTab: (next, sha) => go(sha ? { tab: next, sha } : { tab: next }),
    onShowRow: (name, sha) => {
      // The tab control sets this before it changes the address. Without it, that change scrolls the
      // tabs to the top after this row, and the row is not where you land.
      pickedHere.current = true;
      setShowRow(name);
      go(sha ? { tab: "checks", sha } : { tab: "checks" });
    },
    onPickRun: (run) => void fresh(api.runEvents(run)).then(log.add, () => undefined),
  };
  // What the task's open wait says now, as the task read serves it (path.ts withWait).
  const waits = { title: statusLabel(shown), detail: sayServed(task.held?.said ?? task.starts), parked: task.standing?.over ? "" : sayServed(task.standing?.said) };
  // A task of the page by name, for the Terminal. A review that a newer one replaced is in no answer any more, and its
  // lines stay.
  const nameOf = (id: string): string => (id === page.build?.id ? "Build" : RUN_NAMES[page.runs.find((run) => run.task_id === id)?.kind ?? "plan_review"]);
  const lines = onlyRun ? log.lines.filter((l) => l.run === onlyRun) : page.runs.length ? headed(log.lines, nameOf) : log.lines;

  // Every shared control on the page reads the reader's level for the task (access.ts Holds), so a reader is drawn
  // none. The moves the server serves the reader are drawn all the same (Offered): Cancel and Merge up here, and the
  // panels each move has of its own.
  return (
    <Holds task={task} goal={goal}>
      <PageHeader
        title={planner ? planner : taskName(built)}
        actions={
          <Offered>
            {/* The task's Cancel (taskCommands.ts), with what stopping it does where it is now. */}
            {cancellable && (
              <ConfirmButton
                label={buttonLabel(TASK.cancel)}
                title="Cancel this task?"
                says={cancelSays}
                cancel="Keep the task"
                color="red"
                variant="light"
                leftSection={<IconX size={16} />}
                onConfirm={(run) => run(described(TASK.cancel, { task: task.id }))}
              />
            )}
            <TaskActions
              task={task}
              merged={events.some((e) => e.event_type === "pull_request_merged")}
            />
          </Offered>
        }
      />
          <Stack gap={6}>
            {/* A goal's planning run is a task like any other: said plainly, so it is not taken for the goal's work. */}
            {planner && <Text size="sm" data-testid="planner-task-says">{planner === PLANNER_TASK ? "This task writes the plan for its goal. When it finishes, Muxxy adds its drafts to the goal's plan." : "This task reviews its goal's plan, with a second model, before anyone approves it."}</Text>}
            {(built.name || planner) && <Text size="sm">{built.title}</Text>}
            <Group gap={6}>
              {badge && <span data-testid="page-status"><StatusBadge status={badge} /></span>}
              {says && <Text size="sm" data-testid="issue-says"><Said raw={says} inline /></Text>}
              {/* A blocked task says why beside its badge: the issues it waits for. */}
              {shown === "blocked" && (
                <Group gap={4} data-testid="blocked-why">
                  <Text size="sm" c="dimmed">until</Text>
                  {(task.depends_on ?? []).length ? (
                    (task.depends_on ?? []).map((ref, n, all) => (
                      <Group key={ref} gap={4}>
                        {n > 0 && <Text size="sm" c="dimmed">{n === all.length - 1 ? "and" : ","}</Text>}
                        <IssueLink issueRef={ref} />
                      </Group>
                    ))
                  ) : (
                    <Text size="sm" c="dimmed">the issues it depends on</Text>
                  )}
                  <Text size="sm" c="dimmed">{(task.depends_on ?? []).length > 1 ? "are closed" : "is closed"}</Text>
                </Group>
              )}
              <CopyId id={task.id} />
              <Refreshing on={opened.refreshing} />
            </Group>
          </Stack>
      <ErrorAlert error={failed?.error ?? null} more={failed?.more} />
      {/* One page serves every task, so the commit and the comment one task's panel keeps go with that task. */}
      <ChangeApproval key={task.id} task={task} />
      <ReviewBanner task={{ ...task, status }} events={events} />
      <OperatorReview task={{ ...task, status }} rounds={(task === built && rounds) || []} />
      <BudgetHold task={{ ...task, status }} />
      <WorkflowApproval task={{ ...task, status }} />
      <WaitingToStart task={{ ...task, status }} />
      {/* A task an outside system holds says so in the panel below. */}
      <NoticesFor tasks={[task.id]} waitsOn={system} />
      <TaskManagerPanel task={task} status={status}>
        {TITLES[status] && !system && !ownedByManager(task) && <TaskFailure task={task} status={status} events={events} />}
      </TaskManagerPanel>
      {/* The task's facts, folded away: the timeline below is what the page is for. The fold's own line keeps
          the way back to the goal. Whoever opens it finds it open on the next task too. */}
      <Paper withBorder p="sm" mb="md" data-testid="task-details">
        <Group justify="space-between" wrap="nowrap" gap="md">
          <Text size="sm" lineClamp={1} data-testid="task-details-summary">
            {task.goal_id ? (
              <>
                <Text span c="dimmed">Goal: </Text>
                <Anchor component={Link} to={`/goals/${task.goal_id}`} size="sm" ff={goalName ? undefined : "monospace"}>{goalName ?? task.goal_id}</Anchor>
              </>
            ) : (
              <Text span c="dimmed">This task has no goal</Text>
            )}
          </Text>
          <Button size="compact-sm" variant="subtle" onClick={toggleDetails} aria-expanded={detailsOpen} aria-controls="task-details-body">
            {detailsOpen ? "Hide details" : "Show details"}
          </Button>
        </Group>
        {detailsOpen && (
          <div id="task-details-body" style={{ marginTop: 12 }}>
        <Facts
          items={[
            ["Status", (
              <Text size="sm">
                {badge ? statusLabel(badge) : says}
                {task.cancel_requested && status === "running" && " (cancel requested)"}
              </Text>
            )],
            ...taskTimeFacts(task, events),
            ["Repo", <Code>{built.repo}</Code>],
            // A planner task works for its goal, not an issue: its ref is Muxxy's own, so it shows none. Nor does a pull
            // request goal's task (tasks/kinds.py pull_request and pull_request_review), whose work is its pull request.
            ...(planner || built.kind === "pull_request" || built.kind === "pull_request_review" ? [] : [["Issue", <IssueLink issueRef={built.external_ref} />] as [string, React.ReactNode]]),
            ...(task.goal_id ? [["Goal", <Anchor component={Link} to={`/goals/${task.goal_id}`} size="sm" ff={goalName ? undefined : "monospace"}>{goalName ?? task.goal_id}</Anchor>] as [string, React.ReactNode]] : []),
            ...(plannedBy ? [["Planned by", <Anchor component={Link} to={`/tasks/${plannedBy}`} size="sm">Its planning run</Anchor>] as [string, React.ReactNode]] : []),
            ["Pull request", built.pr_url ? <Group gap="xs"><PrLink url={built.pr_url} /><OpeningSummaryBadge events={builtEvents} /></Group> : <Text size="sm" c="dimmed">None yet</Text>],
            ...provenanceFacts(builtEvents),
            ["Acceptance checks", <Stack gap={2}>{built.acceptance_checks.map((c) => <Code key={c}>{c}</Code>)}</Stack>, TIPS.acceptanceChecks],
            ["Runs", <RunProvenance events={builtEvents} />, TIPS.runs],
            ["Turns and spend", <Stack gap={4}><SpendLine spend={spendOf(builtEvents)} turn={facts.turn} total={spent} running={builtStatus === "running"} model={facts.model} /></Stack>, TIPS.turnsAndSpend],
          ]}
        />
          </div>
        )}
      </Paper>
      {status === "running" && !steerable(events) && newestStep && (
        <Paper withBorder p="sm" mb="md" data-testid="between-runs">
          <Text size="sm">The task is at this step: {newestStep.title}</Text>
        </Paper>
      )}
      {status === "running" && changes && <SteerBox taskId={task.id} events={events} />}
      {/* Several attempts at once is a choice made before a task's first run, not one it can take with a pull request open. */}
      {["queued", "blocked"].includes(builtStatus) && !built.pr_url && changes && (
        <RunAttempts taskId={built.id} attempts={built.attempts ?? 1} />
      )}
      {/* A planning run's checklist opens with the plan it saved, in its steps. */}
      {task.task_type !== "plan" && <Plan events={events} running={status === "running"} />}
      <div ref={tabsTop}>
      <SideScroll chosen={tab}>
      <SegmentedControl
        mb="md"
        value={tab}
        onChange={(v) => setTab(v as Tab)}
        data={TASK_TABS.filter((t) => shownTab(t.id, (built.attempts ?? 1) > 1, !!built.pr_url)).map((t) => ({
          value: t.id,
          label: t.id === "checks" ? checksLabel(checks, !!builtSystem) : t.id === "reviews" ? `Reviews${rounds ? ` (${rounds.length})` : ""}` : t.label,
        }))}
      />
      </SideScroll>
      </div>
      {tab === "reviews" && built.pr_url ? (
        reviewsFailed && !rounds ? (
          <ReadFailed what="this task's reviews" error={reviewsFailed} more={reviews.more} />
        ) : rounds ? (
          <Reviews
            task={{ ...built, status: builtStatus }}
            rounds={rounds}
          />
        ) : <Center h={120}><Loader /></Center>
      ) : tab === "checks" && built.pr_url ? (
        <Checks {...checksRead} system={builtSystem} showRow={showRow} onNewest={() => go({ tab: "checks" })} />
      ) : tab === "spend" ? (
        <>
          {page.runs.map((run) => (
            <Box key={run.task_id} data-testid="planning-spend">
              <SectionTitle right={shared(run) > 1 && <Text size="sm" c="dimmed">Shared by {shared(run)} issues</Text>}>{RUN_NAMES[run.kind]}</SectionTitle>
              <SpendReport taskId={run.task_id} />
            </Box>
          ))}
          {page.runs.length > 0 && page.build && <SectionTitle>Build</SectionTitle>}
          {(page.build || !page.runs.length) && <SpendReport taskId={built.id} />}
        </>
      ) : tab === "attempts" ? (
        <CompareAttempts taskId={built.id} picks={changes} />
      ) : tab === "changes" && built.pr_url ? (
        <>
          <PullSummaries events={builtEvents} />
          <Changes taskId={built.id} comments={changes} />
        </>
      ) : tab === "timeline" ? (
        page.lanes.length ? (
          <Lanes page={page} shown={shown} waits={waits} checks={checks} system={system} usd={spent} pick={onlyRun} folds={folds} needed={needed} {...opening} />
        ) : (
          <TaskPath
            taskId={task.id}
            waits={waits}
            standing={task.standing}
            ended={task.ended}
            events={events}
            checks={checks}
            usd={spent}
            pick={onlyRun}
            planner={task.task_type === "plan"}
            system={system}
            inside={(step) => (savesPlan(step) ? <SavedPlan events={events} /> : null)}
            {...opening}
          />
        )
      ) : (
      <>
      <SectionTitle
        right={running
          ? <Badge variant="dot" color={STREAM_COLORS[log.state] ?? "gray"} tt="none">{log.state}</Badge>
          : ended ? <Text size="xs" c="dimmed">This is the output of the task's past runs</Text> : undefined}
      >Run</SectionTitle>
      {onlyRun && (
        <Group gap="xs" mb="xs">
          <Text size="sm">Showing run <Code>{onlyRun}</Code></Text>
          <Button size="compact-xs" variant="subtle" onClick={() => go({ tab })}>Show every run</Button>
        </Group>
      )}
      {!onlyRun && (system ? <WaitsOnOutside system={system} /> : <NowLine events={events} checks={checks} />)}
      <Paper p={0} style={{ overflow: "hidden" }}>
        <Terminal lines={lines} className="tall" onScrollTop={() => void log.loadOlder()} />
      </Paper>
      </>
      )}
    </Holds>
  );
}
