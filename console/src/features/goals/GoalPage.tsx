import { AlreadyDone } from "./AlreadyDone";
import { SpecView } from "./SpecView";
import { Narrative } from "../narratives/Narrative";
import { UnstickGoal } from "./Unstick";
import { type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { Anchor, Badge, Button, Center, Collapse, Group, Loader, Paper, SegmentedControl, Stack, Table, Text } from "@mantine/core";
import { IconArrowBackUp, IconDownload, IconListCheck, IconPlayerPause, IconPlayerPlay } from "@tabler/icons-react";
import { IssuesPicker } from "./IssuesPicker";
import { STEP_EVENTS } from "../tasks/path";
import { api, issueUrl, trackerTitle, goalStatus, goalTitle, type Goal, type IssueLink as Issue, type IssueProgress, type LabelIssue, type MhEvent, type Task } from "../../api";
import { goalSource } from "../trackers/refs";
import { issueSourceLabel } from "./issueSource";
import { CancelGoal } from "./CancelGoal";
import { ImproveGoal } from "./ImproveGoal";
import { LeftOpenIssues } from "./LeftOpenIssues";
import { GoalBoard, GoalGraph, GoalProgress } from "./GoalBoard";
import { SplitNote } from "./SplitNote";
import { originals } from "./splits";
import { NoSuchRecord, isNotFound } from "../../components/NoSuchRecord";
import { GoalStanding } from "./GoalStanding";
import { goalChanged, useGoalChanged, useGoalStream } from "./goalSync";
import { PlanBody } from "../plan/PlanPage";
import { RemoveIssue } from "./RemoveIssue";
import { GoalFailures, failures } from "./GoalFailures";
import { usd } from "../../money";
import { ApprovedPlan } from "./GoalPlan";
import { NextSteps } from "./NextSteps";
import { EVENT_BY_DO } from "./needActions";
import { OPEN_SETTINGS, PlannerUpdates, SHOW_ISSUES } from "./PlannerUpdates";
import { GoalSpend } from "./GoalSpend";
import { BudgetAlert, BudgetRow, ResumeBudget, budgetStanding, budgetStops } from "./budget";
import { AUTONOMY } from "./autonomy";
import { ActsAs } from "./ActsAs";
import { AssigneeField, AutonomyEdit, DescriptionField, LabelEdit, ParallelEdit, ParentField, PriorityEdit, ReposEdit, TitleField } from "./GoalFields";
import { NotReadyIssues } from "./NotReady";
import { SetAsideIssues } from "./SetAside";
import { HeldActions, StrictIssuesEdit } from "./sizing";
import { ProvenanceEdit, provenanceSummary, type ProvenanceGoal } from "./provenanceHeaders";
import { useEventStream, useInfinite } from "../../hooks";
import { DataTable, Empty, ErrorAlert, Facts, IssueLink, PageHeader, PrLink, ScrollFold, SectionTitle, StatusBadge, when } from "../../components/ui";
import { afterFailedChange } from "../../client";

// How often an open goal's page rereads its issues.
const REFRESH_MS = 5000;

// When the board last refreshed, counted up each second, or why its latest refresh failed.
function Refreshed({ at, error }: { at: number | null; error: string | null }) {
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  if (error) return <Text size="xs" c="red" data-testid="refreshed">not refreshed: {error}</Text>;
  if (at === null) return null;
  const seconds = Math.max(0, Math.round((now - at) / 1000));
  return <Text size="xs" c="dimmed" data-testid="refreshed">updated {seconds < 2 ? "just now" : `${seconds} s ago`}</Text>;
}

// How the note of a refresh that failed starts, so the next one that works can take it away.
const REFRESH_FAILED = "The goal could not be refreshed";

// The goal's issues in a box that scrolls and folds once there are some; an empty goal's one line needs no box.
function ListBox({ count, children }: { count: number; children: ReactNode }) {
  return <ScrollFold count={count} what={`the ${count} issues`}>{children}</ScrollFold>;
}

export function GoalPage() {
  const { goalId = "" } = useParams();
  const navigate = useNavigate();
  const [goal, setGoal] = useState<(Goal & { issues: Issue[] }) | null>(null);
  const [tasks, setTasks] = useState<Record<string, Task>>({});
  // For a goal not started yet: its label's open issues, read but not taken in, so the operator sees what Start runs.
  const [waiting, setWaiting] = useState<(LabelIssue & { repo: string })[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [missing, setMissing] = useState(false);
  // Each issue's progress and what each task spent, for the board, and the position the live stream starts from.
  const [progress, setProgress] = useState<IssueProgress[] | null>(null);
  const [spend, setSpend] = useState<Record<string, number>>({});
  // Each running task's recorded steps, for the board's line that says what it is doing now.
  const [taskSteps, setTaskSteps] = useState<Record<string, MhEvent[]>>({});
  const [spentNow, setSpentNow] = useState<number | undefined>(undefined);
  // Whether the settings are shown: null until the operator says, then as they left it.
  const [settingsOpen, setSettingsOpen] = useState<boolean | null>(null);
  // The planner's panel resolves a need here: "Raise the budget" opens the settings, and "Show the goal's
  // issues" brings them into view.
  useEffect(() => {
    // The settings are scrolled to once they have opened. The wait is cleared if the page goes first: it once
    // fired after a test had torn its page down, and failed the run.
    let scrolling: ReturnType<typeof setTimeout> | undefined;
    const settings = () => {
      setSettingsOpen(true);
      clearTimeout(scrolling);
      scrolling = window.setTimeout(() => document.getElementById("goal-settings-body")?.scrollIntoView({ behavior: "smooth", block: "center" }), 50);
    };
    const issuesShown = () => document.getElementById("goal-issues")?.scrollIntoView({ behavior: "smooth", block: "start" });
    window.addEventListener(OPEN_SETTINGS, settings);
    window.addEventListener(SHOW_ISSUES, issuesShown);
    return () => {
      window.removeEventListener(OPEN_SETTINGS, settings);
      window.removeEventListener(SHOW_ISSUES, issuesShown);
      clearTimeout(scrolling);
    };
  }, []);
  // A link from another page can ask for something on arrival, `?do=`: the plan's approval, its Plan again,
  // the budget, the issues (needActions.tsx). It is done once the goal is shown, and then taken off the address,
  // so a reload does not do it again.
  const [search, setSearch] = useSearchParams();
  const asked = search.get("do");
  const arrived = goal?.id === goalId;
  useEffect(() => {
    if (!asked || !arrived) return;
    const name = EVENT_BY_DO[asked];
    // The plan's approval and its Plan again are on the plan's own page: an old link here is sent on.
    if (asked === "approve" || asked === "replan") return void navigate(`/goals/${goalId}/plan?do=${asked}`, { replace: true });
    // After this render's children have mounted and are listening.
    const timer = window.setTimeout(() => {
      if (name) window.dispatchEvent(new CustomEvent(name));
      setSearch((now) => { now.delete("do"); return now; }, { replace: true });
    }, 300);
    return () => window.clearTimeout(timer);
  }, [asked, arrived, setSearch]);
  const [from, setFrom] = useState<number | null>(null);
  // When the board last reread its issues, and why its latest reread failed, if it did.
  const [refreshed, setRefreshed] = useState<number | null>(null);
  const [refreshError, setRefreshError] = useState<string | null>(null);
  // For a goal no sweep covers: when its issues' states were read from GitHub, and whether every one was.
  const [states, setStates] = useState<{ at: string; complete: boolean } | null>(null);
  const [view, setView] = useState<"board" | "graph" | "table" | null>(null);
  const [systemParallel, setSystemParallel] = useState<number | null>(null);
  useEffect(() => {
    api.limits().then((l) => setSystemParallel(l.max_parallel), () => setSystemParallel(null));
  }, []);
  const [picking, setPicking] = useState(false);
  const [spending, setSpending] = useState(false);

  // quiet: a timed refresh, which rereads the goal and its tasks but not its label's issues on the code host.
  const load = useCallback(async (quiet = false) => {
    try {
      const g = await api.goal(goalId).catch((err) => {
        if (isNotFound(err)) setMissing(true);
        throw err;
      });
      setGoal(g);
      const page = await api.tasks({ goalId }, 0, 1000);
      setTasks(Object.fromEntries(page.items.map((t) => [t.id, t])));
      // A refresh that worked ends the note of one that did not: a passing failure leaves no banner behind.
      setError((now) => (now?.startsWith(REFRESH_FAILED) ? null : now));
      if (quiet) return;
      if (goalStatus(g) === "not_started" && g.label) {
        const found = await Promise.all(
          g.repos.map(async (repo) => (await api.labelIssues(repo, g.label!, goalSource(g))).map((issue) => ({ ...issue, repo }))),
        );
        setWaiting(found.flat());
      } else {
        setWaiting(null);
      }
    } catch (err) {
      setError(`${REFRESH_FAILED}: ${err instanceof Error ? err.message : String(err)}`);
    }
  }, [goalId]);

  useEffect(() => {
    void load();
  }, [load]);

  const loadProgress = useCallback(async () => {
    try {
      const read = await api.goalIssuesChecked(goalId);
      const issues = read.issues;
      setStates(read.states_checked_at ? { at: read.states_checked_at, complete: read.states_complete !== false } : null);
      // What each task's runs spent and the goal's total, from the one place that adds it up: the same read
      // as the goal's Spend window, so the board, the budget line and that window never disagree.
      const cost = issues.some((i) => i.task_id) ? await api.goalSpend(goalId) : null;
      const spent: Record<string, number> = {};
      for (const task of cost?.tasks ?? []) spent[task.task_id] = Number(task.usd) || 0;
      setProgress(issues);
      setSpend(spent);
      const running = issues.filter((i) => i.task_id && i.task_status === "running").map((i) => i.task_id!);
      if (running.length) {
        // Beside the rest, not before it: the board shows without this line if the read is slow or fails.
        void api.taskEvents(running, STEP_EVENTS).then((found) => {
          const by: Record<string, MhEvent[]> = {};
          for (const e of found) if (e.task_id) (by[e.task_id] ??= []).push(e);
          setTaskSteps(by);
        }, () => undefined);
      } else {
        setTaskSteps({});
      }
      setSpentNow(cost ? Number(cost.usd) || 0 : 0);
      setRefreshed(Date.now());
      setRefreshError(null);
    } catch (err) {
      // The board keeps what it shows; the header says the reload failed and why.
      setRefreshError(err instanceof Error ? err.message : String(err));
    }
  }, [goalId]);

  // The board stays current while it is open. It listens to the tasks it knows for changes within a second,
  // and rereads the goal's issues every few seconds, because an issue with no task yet has nothing to listen
  // to: without that, a started goal's cards sat in Queued until a reload. Not while the tab is hidden.
  const closed = goal ? ["met", "canceled"].includes(goal.status) : true;
  // Whatever changes the goal (an action here, the planner, a run, another operator), every part of this page
  // reads again together (goalSync.ts). The timer under this is the fallback for while the stream is down.
  useGoalStream(closed ? undefined : goalId);
  useGoalChanged(goalId, () => {
    void load(true);
    void loadProgress();
  });
  useEffect(() => {
    if (closed) return;
    const refresh = () => {
      if (document.hidden) return;
      void loadProgress();
      void load(true);
    };
    const timer = setInterval(refresh, REFRESH_MS);
    document.addEventListener("visibilitychange", refresh);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", refresh);
    };
  }, [closed, load, loadProgress]);

  useEffect(() => {
    void loadProgress();
    api.latestPosition().then((r) => setFrom(Number.isFinite(r.latest_position) ? r.latest_position : null), () => setFrom(null));
  }, [loadProgress]);

  // Cards move as the goal's tasks record events: one reload of the progress per burst of events.
  const pending = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  // The issues the goal works on: one that is not ready is listed apart, and is not counted as left to do.
  const working = useMemo(() => (progress ?? []).filter((i) => !i.waits_for_status && !i.set_aside), [progress]);
  // What each issue is called and was split into or from, for the table, whose rows hold neither.
  const byRef = useMemo(() => new Map((progress ?? []).map((i) => [i.ref, i])), [progress]);
  const splitFrom = useMemo(() => originals(progress ?? []), [progress]);
  const taskIds = useMemo(() => (progress ?? []).flatMap((i) => (i.task_id ? [i.task_id] : [])), [progress]);
  useEventStream(taskIds, from, (e) => {
    if (e.event_type === "turn_started" || e.event_type === "tool_call" || e.event_type === "tool_result") return;
    clearTimeout(pending.current);
    pending.current = setTimeout(() => {
      void loadProgress();
      void load();
    }, 1000);
  });
  useEffect(() => () => clearTimeout(pending.current), []);

  useEffect(() => {
    if (goal) document.title = `${goalTitle(goal)} · Muxxy`;
  }, [goal]);

  async function act(action: () => Promise<unknown>) {
    try {
      await action();
      setError(null);
      // The action changed what the goal's issues are doing: the board rereads at once, with the goal, and
      // so does every other part of the page.
      await Promise.all([load(), loadProgress()]);
      goalChanged(goalId);
    } catch (err) {
      // What was pressed did not happen: say so, since reloading would not do it either.
      const after = afterFailedChange(err);
      setError(
        `${after === "Nothing changed." ? "That did not happen" : "No answer came back"}: ${err instanceof Error ? err.message : String(err)}. ` +
          (after === "Nothing changed." ? "Nothing changed; press it again, or fix what the message names first" : after),
      );
    }
  }

  // Save one field the operator edited in place, and show the saved goal. A refusal throws, for the field to show.
  async function saveField(fields: Partial<Goal>) {
    const saved = await api.patchGoal(goalId, fields);
    setGoal((now) => (now ? { ...now, ...saved, issues: now.issues } : now));
    goalChanged(goalId);
    // A new label or repos changes which open issues a goal not started yet would take in.
    if ("label" in fields || "repos" in fields) void load();
    // New repos let go of the issues with no task yet in the repos dropped.
    if ("repos" in fields) void loadProgress();
  }

  // A goal's issues are all in one response; the table reads ahead through them 50 at a time.
  const issues = useMemo(() => goal?.issues ?? [], [goal]);
  const shown = useInfinite(
    async (offset, limit) => ({ items: issues.slice(offset, offset + limit), total: issues.length }),
    50,
    `${goalId}:${issues.length}`,
  );

  if (!goal && missing) return <NoSuchRecord kind="goal" id={goalId} />;
  if (!goal) return error ? <ErrorAlert error={error} /> : <Center h={240}><Loader /></Center>;
  const open = !["met", "canceled"].includes(goal.status);
  const status = goalStatus(goal);
  // An active goal opens on its board; any other on the table, until the operator picks a view.
  const shownView = view ?? (goal.status === "active" ? "board" : "table");
  const editable = { goal, readOnly: !open, save: saveField };
  // Settings are open until the goal has issues, then folded unless the operator opened them.
  // A goal being planned, or one with a plan, shows its plan first: its settings stay folded to one line.
  const showSettings = settingsOpen ?? (issues.length === 0 && !goal.planned && goal.status !== "planning");
  // The tasks the failures alert above the board already explains, so the standing alert does not list them again.
  const explained = new Set(progress ? failures(progress).flatMap((i) => (i.task_id ? [i.task_id] : [])) : []);
  // What the goal's runs have spent, once the board has added it up: newer than the planner's last look.
  // (spentNow: read with the board, newer than the figure the goal came with.)

  // What the goal was created from, joined as "a and b" or "a, b and c". Empty when none is recorded.
  const sources = (goal.source ?? []).map((x) => x.trim()).filter(Boolean);
  const sourceText = sources.length > 1 ? sources.slice(0, -1).join(", ") + " and " + sources[sources.length - 1] : (sources[0] ?? "");

  return (
    <>
      <PageHeader
        title={<TitleField {...editable} />}
        description={
          <Stack gap={6}>
            {/* Named, so it is told apart from the narrative under it: this is what the goal is for. */}
            <Text
              size="xs"
              fw={650}
              c="dimmed"
              tt="uppercase"
              data-testid="goal-summary-heading"
              title={sourceText ? "Goal summary - Created from " + sourceText : undefined}
              style={{ letterSpacing: 0.4, overflowWrap: "anywhere" }}
            >
              Goal summary
              {sourceText && (
                <>
                  {" - Created from "}
                  {/* The source is shown as it was recorded: a label or spec name keeps its case. */}
                  <span style={{ textTransform: "none" }}>{sourceText}</span>
                </>
              )}
            </Text>
            <DescriptionField {...editable} />
            {/* While the goal can still change: the rewritten description is saved as the goal's at once. */}
            {open && (
              <ImproveGoal
                statement={goal.statement}
                context={{ goal_id: goal.id }}
                onAccept={async (statement) => {
                  const saved = await api.acceptEnrichment(goal.id, statement);
                  setGoal((now) => (now ? { ...now, ...saved, issues: now.issues } : now));
                }}
              />
            )}
            <Group gap="xs"><StatusBadge status={status} /><Text size="sm" c="dimmed" ff="monospace">{goal.id}</Text></Group>
          </Stack>
        }
        actions={
          <>
            {goal.status === "active" && (
              <>
                <Button leftSection={<IconDownload size={16} />} onClick={() => act(() => api.goalAction(goal.id, "sweep"))}>Check for new issues now</Button>
                <Button variant="default" leftSection={<IconPlayerPause size={16} />} onClick={() => act(() => api.goalAction(goal.id, "pause"))}>Pause</Button>
              </>
            )}
            {status === "not_started" && (
              <Button leftSection={<IconPlayerPlay size={16} />} onClick={() => act(() => api.goalAction(goal.id, "resume"))}>Start</Button>
            )}
            {["paused", "stalled"].includes(status) && (
              <Button leftSection={<IconPlayerPlay size={16} />} onClick={() => act(() => api.goalAction(goal.id, "resume"))}>Resume</Button>
            )}
            {/* Stopped by its budget, or past it and heading there: Resume raises the budget. */}
            {budgetStops(goal) && ["active", "budget_exhausted"].includes(goal.status) && budgetStanding(goal, spentNow) !== "ok" && (
              <ResumeBudget goalId={goal.id} goal={goal} onResumed={() => void act(async () => undefined)} />
            )}
            {!open && (
              <Button leftSection={<IconArrowBackUp size={16} />} onClick={() => act(() => api.goalAction(goal.id, "reopen"))}>Reopen goal</Button>
            )}
            {open && (
              <Button variant="default" leftSection={<IconListCheck size={16} />} onClick={() => setPicking(true)}>Add issues</Button>
            )}
            {open && (
              <CancelGoal
                tasks={Object.values(tasks)}
                createdIssues={!!goal.planned && !!goal.plan_approved_at}
                tracker={trackerTitle(goal.tracker ?? "github")}
                onCancel={async (closeIssues) => {
                  let left: string[] = [];
                  await act(async () => {
                    left = (await api.cancelGoal(goal.id, closeIssues)).issues?.errors ?? [];
                  });
                  // The goal is canceled all the same: say which of its issues are still open, and why.
                  if (left.length) setError(`The goal is canceled, and ${left.length === 1 ? "one of its issues" : `${left.length} of its issues`} could not be closed: ${left.join("; ")}. Close ${left.length === 1 ? "it" : "them"} in ${trackerTitle(goal.tracker ?? "github")}.`);
                }}
              />
            )}
          </>
        }
      />
      <ErrorAlert error={error} />
      {/* The goal's introduction: its summary above, where it was planned from, and the story of its work so
          far. A goal still being planned has no work to tell of, and its summary already says what it is for. */}
      {goal.spec && <SpecView goalId={goal.id} spec={goal.spec} />}
      {goal.status !== "planning" && (
        <Narrative title="Narrative so far" path={`/v1/goals/${goal.id}/narrative`} watch={`${goal.status}:${Object.values(tasks).map((t) => t.status).join(",")}`} />
      )}
      {/* An ended goal says what it left open in its tracker, with the button that closes it. */}
      {!open && <LeftOpenIssues goalId={goal.id} tracker={trackerTitle(goal.tracker ?? "github")} onClosed={() => void Promise.all([load(), loadProgress()])} />}
      <BudgetAlert goal={goal} spent={spentNow} onResumed={() => void act(async () => undefined)} />
      <GoalStanding standing={goal.standing} explained={explained} budgetShown={budgetStanding(goal, spentNow) !== "ok"} planning={goal.status === "planning"} />
      {/* A goal being planned shows its plan here, laid out for its decision, so the operator reads it where they
          land. Otherwise the planner's word on the goal leads the page. */}
      {goal.status === "planning" ? (
        <PlanBody
          goal={goal}
          onChanged={() => void load(true)}
          onApproved={() => {
            // Approved: the goal is running now, and every part of the page says so in the same moment.
            void load().then(() => goalChanged(goalId));
            void loadProgress();
          }}
        />
      ) : (
        <PlannerUpdates goalId={goal.id} open={open} label={goal.label ?? null} />
      )}
      {/* What the planner would do next: by itself once the goal has ended, and when asked while it runs. */}
      <NextSteps goalId={goal.id} ended={!open} planning={goal.status === "planning"} watch={`${goal.status}:${Object.values(tasks).map((t) => t.status).join(",")}`} />
      {/* The plan waiting for approval comes next, above the settings: it is what the operator decides on. */}
      <IssuesPicker
        opened={picking}
        onClose={() => setPicking(false)}
        repos={goal.repos}
        chosen={issues.map((i) => i.ref)}
        goalId={goal.id}
        source={goalSource(goal)}
        action="Add to goal"
        onPick={async (refs) => {
          const held = new Set(issues.map((i) => i.ref));
          const added = refs.filter((r) => !held.has(r));
          if (added.length) await api.addIssues(goal.id, added);
          await load();
          await loadProgress();
        }}
      />
      {/* The goal's settings, folded away once it has work to show: the board is what the page is for, and
          one line says what the settings are. Open on a goal with no issues yet, which is when they are set. */}
      <AlreadyDone goalId={goal.id} tasks={Object.values(tasks)} watch={goal.status} />
      <Paper withBorder p="sm" mb="md" data-testid="goal-settings">
        <Group justify="space-between" wrap="nowrap" gap="md">
          <Text size="sm" c="dimmed" lineClamp={1} data-testid="goal-settings-summary" style={{ flex: 1, minWidth: 0 }}>
            <Text span fw={600} c="var(--mantine-color-text)">Settings</Text>
            {" · "}{[
              goal.label ? `label ${goal.label}` : "no label",
              goal.repos.join(", "),
              goal.max_usd ? `budget ${usd(goal.max_usd)}` : "no budget",
              AUTONOMY[goal.autonomy ?? (goal.auto_merge ? "full" : "standard")].label.toLowerCase(),
              ...provenanceSummary((goal as ProvenanceGoal).provenance),
            ].join(" · ")}
          </Text>
          <Button size="compact-sm" variant="subtle" style={{ flexShrink: 0 }} onClick={() => setSettingsOpen(!showSettings)} aria-expanded={showSettings} aria-controls="goal-settings-body">
            {showSettings ? "Hide settings" : "Show and edit settings"}
          </Button>
        </Group>
        <Collapse expanded={showSettings} id="goal-settings-body">
          <div style={{ marginTop: 12 }}>
          <Facts
            items={[
              [
                "Where its issues come from",
                <Stack gap={0}>
                  <Text size="sm">{issueSourceLabel(goal.modality)}</Text>
                  <Text size="sm" c="dimmed">Set when the goal was created. It can't be changed.</Text>
                </Stack>,
              ],
              // One tracker for all the goal's issues, fixed when it was created.
              [
                "Issue tracker",
                <Text size="sm">
                  {trackerTitle(goal.tracker ?? "github")}
                  {Object.entries(goal.tracker_settings ?? {}).filter(([name]) => name !== "assignee" && name !== "parent").map(([name, value]) => (name === "assigned" && value === "yes" ? ", takes the issues assigned to Muxxy" : `, ${name} ${value}`)).join("")}
                  <Text span size="sm" c="dimmed" display="block">Set when the goal was created. It can't be changed.</Text>
                </Text>,
              ],
              ["Assignee", <AssigneeField goal={goal} />],
              // Only Jira has a parent setting.
              ...(goal.tracker === "jira" ? [["Parent", <ParentField goal={goal} />] as [string, ReactNode]] : []),
              ["Label", <LabelEdit {...editable} />],
              ["Repos", <ReposEdit {...editable} />],
              ["GitHub access", <ActsAs goal={goal} readOnly={!open} />],
              ["How much Muxxy does without asking", <AutonomyEdit {...editable} />],
              // The amount, what happens when it is reached, and the allowed overage, in one row.
              ["Budget", <BudgetRow {...editable} />],
              ["Priority", <PriorityEdit {...editable} />],
              ["Parallel tasks", <ParallelEdit {...editable} system={systemParallel} />],
              ["Don't start incomplete issues", <StrictIssuesEdit goal={goal} readOnly={!open} save={(fields) => saveField(fields as Partial<Goal>)} />],
              ["Mark new files with their run", <ProvenanceEdit goal={goal} readOnly={!open} save={(fields) => saveField(fields as Partial<Goal>)} />],
              ["Created", <Text size="sm">{goal.created_by}, {when(goal.created_at)}</Text>],
              ["Started", <Text size="sm">{goal.started_at ? when(goal.started_at) : "Not started"}</Text>],
              ...(goal.closed_at ? [[goal.status === "met" ? "Met" : "Ended", <Text size="sm">{when(goal.closed_at)}</Text>] as [string, ReactNode]] : []),
            ]}
          />
          </div>
        </Collapse>
      </Paper>

      {waiting && (
        <>
          <SectionTitle>Open issues with this goal's label</SectionTitle>
          <Text size="sm" c="dimmed" mb="sm">
            These are not part of the goal yet. When you press Start, each one becomes a task, unless another goal already has it.
          </Text>
          {waiting.length ? (
            <DataTable head={["Issue", "Title", "Updated", "Already in goal"]}>
              {waiting.map((i) => (
                <Table.Tr key={i.ref}>
                  <Table.Td><IssueLink issueRef={i.ref} /></Table.Td>
                  <Table.Td><Text size="sm">{i.title}</Text></Table.Td>
                  <Table.Td><Text size="sm" c="dimmed">{when(i.updated_at)}</Text></Table.Td>
                  <Table.Td>
                    {i.held_by && <Anchor component={Link} to={`/goals/${i.held_by}`} ff="monospace" size="xs">{i.held_by}</Anchor>}
                  </Table.Td>
                </Table.Tr>
              ))}
            </DataTable>
          ) : (
            <Empty>
              No open issue has the label <Badge variant="outline" tt="none" radius="sm">{goal.label}</Badge> in the goal's repos yet. Add the label to an issue, or pick issues with Add issues.
            </Empty>
          )}
        </>
      )}

      {/* Once approved, what the planner said stays at the head of the goal's work. */}
      {goal.status !== "planning" && goal.plan_approved_at && (
        <ApprovedPlan goal={goal} onPlanAgain={["active", "stalled"].includes(goal.status) ? () => void Promise.all([load(), loadProgress()]) : undefined} />
      )}

      <div id="goal-issues" />
      {/* A goal being planned with no issue yet lists its tasks in the plan above: a section here saying there are
          none contradicted it. */}
      {!(goal.status === "planning" && issues.length === 0) && (
      <>
      <SectionTitle
        right={
          issues.length > 0 && (
            <Group gap="md">
            {states && (
              <Text size="xs" c="dimmed" data-testid="states-checked">
                {states.complete ? "issue states read from " + trackerTitle(goal.tracker ?? "github") : "some issue states could not be read from " + trackerTitle(goal.tracker ?? "github") + "; last tried"} {when(states.at)}
              </Text>
            )}
            <Refreshed at={refreshed} error={refreshError} />
            <SegmentedControl
              size="xs"
              value={shownView}
              onChange={(v) => setView(v as "board" | "graph" | "table")}
              data={[{ value: "board", label: "Board" }, { value: "graph", label: "Graph" }, { value: "table", label: "Table" }]}
            />
            </Group>
          )
        }
      >
        Issues and tasks
      </SectionTitle>
      {open && <UnstickGoal goalId={goal.id} watch={Object.values(tasks).map((t) => `${t.id}:${t.status}:${t.waiting_on ?? ""}`).join(",")} onChanged={() => void Promise.all([load(), loadProgress()])} />}
      {progress && <GoalFailures issues={progress} tasks={tasks} ended={!open} onChanged={() => void Promise.all([load(), loadProgress()])} />}
      {progress && <NotReadyIssues goalId={goal.id} issues={progress} readOnly={!open} onChanged={() => void Promise.all([load(), loadProgress()])} />}
      {progress && <SetAsideIssues goalId={goal.id} issues={progress} status={goal.status} onChanged={() => void Promise.all([load(), loadProgress()])} />}
      {working.length > 0 && <GoalProgress issues={working} all={progress ?? undefined} spend={spend} budget={goal.max_usd} goal={goal} onSpend={() => setSpending(true)} />}
      <GoalSpend goalId={goal.id} goalName={goalTitle(goal)} opened={spending} onClose={() => setSpending(false)} />
      <ListBox count={issues.length}>
      {issues.length > 0 && progress && shownView === "board" ? (
        <GoalBoard
          issues={working}
          all={progress}
          tasks={tasks}
          spend={spend}
          steps={taskSteps}
          goalId={open ? goal.id : undefined}
          onFixed={() => void Promise.all([load(), loadProgress()])}
          actions={(i) => (
            <HeldActions goalId={goal.id} label={goal.label} issue={i} readOnly={!open} onChanged={() => void Promise.all([load(), loadProgress()])} />
          )}
        />
      ) : issues.length > 0 && progress && shownView === "graph" ? (
        <GoalGraph issues={working} all={progress} tasks={tasks} ended={!open} />
      ) : issues.length ? (
        <DataTable head={["Task", "Issue state", "Task status", "Pull request", "Waits on", ""]}>
          {shown.items.map((i) => {
            const task = i.task_id ? tasks[i.task_id] : undefined;
            const read = byRef.get(i.ref);
            const to = i.task_id ? `/tasks/${i.task_id}` : null;
            // The task's title, else the progress read's, else the label queue's, which has it before progress loads.
            const title = task?.title || read?.title || waiting?.find((w) => w.ref === i.ref)?.title;
            // A row with a task opens it: a click, Enter, or Ctrl- or Cmd-click for a new tab, as a link does.
            const open = (newTab: boolean) => {
              if (!to) return;
              if (newTab) window.open(to, "_blank", "noopener");
              else navigate(to);
            };
            const running = task?.status === "running" || task?.status === "taken_over";
            return (
              <Table.Tr
                key={i.ref}
                data-testid={`issue-row-${i.ref}`}
                role={to ? "link" : undefined}
                tabIndex={to ? 0 : undefined}
                aria-label={to ? `Open task ${task?.title ?? i.task_id}` : undefined}
                onClick={to ? (e) => open(e.ctrlKey || e.metaKey) : undefined}
                onKeyDown={to ? (e) => e.key === "Enter" && open(e.ctrlKey || e.metaKey) : undefined}
                style={{
                  cursor: to ? "pointer" : "default",
                  boxShadow: running ? "inset 3px 0 0 var(--mantine-color-teal-6)" : undefined,
                }}
              >
                <Table.Td maw={420}>
                  {title ? (
                    !to && issueUrl(i.ref) ? (
                      <Anchor href={issueUrl(i.ref)!} target="_blank" fw={500} size="sm" onClick={(e) => e.stopPropagation()}>{title}</Anchor>
                    ) : (
                      <Text fw={500} size="sm">{title}</Text>
                    )
                  ) : null}
                  {!i.task_id && !read?.was_split && <Text size="sm" c="dimmed">No task</Text>}
                  {/* The issue link opens GitHub, not the task. */}
                  <span onClick={(e) => e.stopPropagation()} onKeyDown={(e) => e.stopPropagation()}><IssueLink issueRef={i.ref} /></span>
                  {read && <SplitNote issue={read} from={splitFrom.get(i.ref)} />}
                </Table.Td>
                <Table.Td><Text size="sm">{i.state}</Text></Table.Td>
                <Table.Td>
                  {task ? <StatusBadge status={task.status} /> : i.refused_reason && <StatusBadge status="refused" />}
                  {i.refused_reason && <Text size="sm" c="dimmed" mt={4}>{i.refused_reason}</Text>}
                </Table.Td>
                <Table.Td onClick={(e) => e.stopPropagation()}>
                  {task?.pr_url && <PrLink url={task.pr_url} />}
                </Table.Td>
                {/* Each issue it waits on, as a link to it in its tracker: it opens there, not the task. */}
                <Table.Td onClick={(e) => e.stopPropagation()} data-testid="waits-on">
                  <Stack gap={2}>{i.depends_on.map((d) => <IssueLink key={d} issueRef={d} />)}</Stack>
                </Table.Td>
                <Table.Td>
                  {!["met", "canceled"].includes(goal.status) && <RemoveIssue goalId={goal.id} issueRef={i.ref} task={task} onRemoved={() => void Promise.all([load(), loadProgress()])} />}
                </Table.Td>
              </Table.Tr>
            );
          })}
        </DataTable>
      ) : status === "not_started" ? (
        <Empty>No tasks yet. They appear when the goal starts.</Empty>
      ) : goal.status === "planning" ? (
        <Empty>No tasks yet. They're created when you approve the plan.</Empty>
      ) : goal.tracker === "mh" ? (
        <Empty>No tasks yet. Once you approve the plan, its tasks appear here within a minute.</Empty>
      ) : (
        <Empty>
          No issues yet. {goal.label ? <>Label an open issue <Badge variant="outline" tt="none" radius="sm">{goal.label}</Badge> in one of the goal's repos, or pick issues with Add issues.</> : "Pick issues with Add issues."} Muxxy picks them up within a minute, or right away when you press Check for new issues now.
        </Empty>
      )}
      </ListBox>
      </>
      )}
      <div ref={shown.sentinel} />
    </>
  );
}
