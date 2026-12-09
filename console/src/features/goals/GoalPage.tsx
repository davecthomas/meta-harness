import { errorText } from "../../components/ReadFailed";
import { type ReactNode, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useReread } from "../../data";
import { useParams, useSearchParams } from "react-router-dom";
import { ActionIcon, Center, Group, Loader, Menu, Stack, Tabs, Text } from "@mantine/core";
import { IconArrowBackUp, IconDownload, IconDots, IconListCheck, IconPlayerPause, IconPlayerPlay, IconX } from "@tabler/icons-react";
import { ChangeGoal } from "./ChangeGoal";
import { GoalChanges } from "./GoalChanges";
import { IssuesPicker } from "./IssuesPicker";
import { GOAL_TABS, openingTab, type GoalTabProps } from "./tabs";
import { NeedMark, needTab, useTabNeeds } from "./tabs/needMarks";
import { STEP_EVENTS } from "../tasks/path";
import { api, trackerTitle, goalStatus, goalTitle, type Goal, type GoalMove, type IssueLink as Issue, type IssueProgress, type LabelIssue, type MhEvent, type Task } from "../../api";
import { goalSource } from "../trackers/refs";
import { RunningTimer } from "./RunningTimer";
import { CancelGoal } from "./CancelGoal";
import { ImproveGoal } from "./ImproveGoal";
import { NoSuchRecord, isNotFound } from "../../components/NoSuchRecord";
import { WaitsFor } from "./WaitsFor";
import { GoalStanding } from "./GoalStanding";
import { HealthProblem } from "./HealthProblem";
import { goalChanged, useGoalChanged, useGoalStream } from "./goalSync";
import { useGoalNeeds } from "../overview/needsYou";
import { goalBadge } from "../../components/Outside";
import { SideScroll } from "../../components/SideScroll";
import { ActionButton } from "../../components/ActionButton";
import { EVENT_BY_DO, NEED_PARAM } from "./needActions";
import { OPEN_SETTINGS, SHOW_ISSUES } from "./PlannerUpdates";
import { BudgetAlert, ResumeBudget } from "./budget";
import { DescriptionField, TitleField } from "./GoalFields";
import { useEventStream } from "../../hooks";
import { ErrorAlert, PageHeader, StatusBadge, usePageTitle, usePhone } from "../../components/ui";
import { afterFailedChange } from "../../client";
import { sayEach } from "./sayEach";

// How often an open goal's page rereads its issues.
const REFRESH_MS = 5000;

// How the note of a refresh that failed starts, so the next one that works can take it away.
const REFRESH_FAILED = "The goal could not be refreshed";

// What each served goal move's button says and does; raise_budget and cancel have dialogs of their own.
// doing: what the button says from the click until the service answers (ActionButton).
const MOVE_BUTTONS: Partial<Record<GoalMove, { label: string; doing: string; action: "pause" | "resume" | "reopen" | "sweep"; icon: ReactNode; variant?: string }>> = {
  build: { label: "Build this plan", doing: "Starting…", action: "resume", icon: <IconPlayerPlay size={16} /> },
  start: { label: "Start", doing: "Starting…", action: "resume", icon: <IconPlayerPlay size={16} /> },
  resume: { label: "Resume", doing: "Resuming…", action: "resume", icon: <IconPlayerPlay size={16} /> },
  reopen: { label: "Reopen goal", doing: "Reopening…", action: "reopen", icon: <IconArrowBackUp size={16} /> },
  sweep: { label: "Check for new issues now", doing: "Checking…", action: "sweep", icon: <IconDownload size={16} /> },
  pause: { label: "Pause", doing: "Pausing…", action: "pause", icon: <IconPlayerPause size={16} />, variant: "default" },
};

// The tab each ?do= link opens: the one that holds what it asks for.
const TAB_BY_DO: Record<string, string> = { approve: "plan", replan: "plan", budget: "settings", issues: "work" };

// One of the header's action buttons. run: what its menu item does on a phone; own: it has a dialog of its own, so
// the menu item presses the button itself.
type HeaderButton = { key: string; label: string; icon: ReactNode; node: ReactNode; run?: () => void; own?: boolean };

// How many action buttons stay in the header's row on a phone; the rest go behind the "More" button.
const PHONE_BUTTONS = 2;

export function GoalPage() {
  const phone = usePhone();
  const hidden = useRef<Record<string, HTMLDivElement | null>>({});
  const { goalId = "" } = useParams();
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
  // The selected tab is the address's ?tab=<id>, so a link, a reload, Back and Forward open it. Without a known
  // one the goal's status says which tab opens, and nothing is written to the address for that.
  const [search, setSearch] = useSearchParams();
  const setSearchRef = useRef(setSearch);
  setSearchRef.current = setSearch;
  const lastSave = useRef<Promise<string | undefined>>(Promise.resolve(undefined));
  const asked = search.get("do");
  const askedTab = asked ? TAB_BY_DO[asked] : undefined;
  const tabParam = search.get("tab");
  // A link to a need, ?need=<action>, opens the tab the need belongs to (tabs/needMarks.tsx).
  const needAsked = needTab(search.get(NEED_PARAM))?.id;
  const picked = askedTab ?? needAsked ?? (GOAL_TABS.some((t) => t.id === tabParam) ? tabParam : null);
  // The tab shown now, kept for the handlers below, which do nothing when their tab is already shown.
  const shown = useRef<string | null>(null);
  // Where the page was scrolled in each tab, put back when the tab is shown again.
  const scrolls = useRef<Record<string, number>>({});
  const goTab = useCallback((id: string, replace = false) => {
    if (shown.current === id) return;
    if (shown.current) scrolls.current[shown.current] = window.scrollY;
    shown.current = id;
    setSearchRef.current((now) => { const next = new URLSearchParams(now); next.set("tab", id); return next; }, { replace });
  }, []);
  useLayoutEffect(() => {
    if (picked === null) return;
    const want = scrolls.current[picked] ?? 0;
    if (window.scrollY !== want) window.scrollTo(0, want);
  }, [picked]);
  // The planner's panel resolves a need here: ?do=budget shows the settings, and "Show the goal's issues"
  // shows the work. "Raise the budget" opens the need's own tab (tabs/needMarks.tsx).
  useEffect(() => {
    // What is asked for is scrolled to once its tab has shown. The wait is cleared if the page goes first: it once
    // fired after a test had torn its page down, and failed the run.
    let scrolling: ReturnType<typeof setTimeout> | undefined;
    const show = (id: string, target: string, block: ScrollLogicalPosition) => {
      goTab(id);
      clearTimeout(scrolling);
      scrolling = window.setTimeout(() => document.getElementById(target)?.scrollIntoView({ behavior: "smooth", block }), 50);
    };
    const settings = () => show("settings", "goal-settings-body", "center");
    const issuesShown = () => show("work", "goal-issues", "start");
    window.addEventListener(OPEN_SETTINGS, settings);
    window.addEventListener(SHOW_ISSUES, issuesShown);
    return () => {
      window.removeEventListener(OPEN_SETTINGS, settings);
      window.removeEventListener(SHOW_ISSUES, issuesShown);
      clearTimeout(scrolling);
    };
  }, [goTab]);
  // A link from another page can ask for something on arrival, ?do=: the plan's approval, its Plan again,
  // the budget, the issues (needActions.tsx). The tab that holds it opens, the action is done once the goal is
  // shown, and then ?do= is taken off the address, so a reload does not do it again. Other values stay.
  const arrived = goal?.id === goalId;
  const planning = !!goal?.planning;
  // How many of the goal's needs are in each tab, for its mark; and a need's button opens its tab at it.
  const marks = useTabNeeds(goalId, goTab, arrived);
  // The goal's needs, from the one list every page reads (needsYou.ts).
  const goalNeeds = useGoalNeeds()(goalId);
  useEffect(() => {
    if (!asked || !arrived) return;
    const name = EVENT_BY_DO[asked];
    // A plan being decided does its own approval and Plan again from ?do= (PlanPage.tsx) and takes it off: the
    // address only gets the tab here, with ?do= left for it.
    if (askedTab === "plan" && planning) {
      setSearchRef.current((now) => { const next = new URLSearchParams(now); next.set("tab", "plan"); return next; }, { replace: true });
      return;
    }
    // After this render's children have mounted and are listening.
    const timer = window.setTimeout(() => {
      if (askedTab) shown.current = askedTab;
      if (name) window.dispatchEvent(new CustomEvent(name));
      setSearchRef.current((now) => { const next = new URLSearchParams(now); next.delete("do"); if (askedTab) next.set("tab", askedTab); return next; }, { replace: true });
    }, 300);
    return () => window.clearTimeout(timer);
  }, [asked, askedTab, arrived, planning]);
  const [from, setFrom] = useState<number | null>(null);
  // When the board last reread its issues, and why its latest reread failed, if it did.
  const [refreshed, setRefreshed] = useState<number | null>(null);
  const [refreshError, setRefreshError] = useState<string | null>(null);
  // For a goal no sweep covers: when its issues' states were read from GitHub, and whether every one was.
  const [states, setStates] = useState<{ at: string; complete: boolean } | null>(null);
  const [picking, setPicking] = useState(false);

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
      setError(`${REFRESH_FAILED}: ${errorText(err)}`);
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
      const running = issues.filter((i) => i.task_id && i.at_work).map((i) => i.task_id!);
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
      setRefreshError(errorText(err));
    }
  }, [goalId]);

  // The board stays current while it is open. It listens to the tasks it knows for changes within a second,
  // and rereads the goal's issues every few seconds, because an issue with no task yet has nothing to listen
  // to: without that, a started goal's cards sat in Queued until a reload. Not while the tab is hidden.
  const closed = goal ? !!goal.ended : true;
  // Whatever changes the goal (an action here, the planner, a run, another operator), every part of this page
  // reads again together (goalSync.ts). The timer under this is the fallback for while the stream is down.
  useGoalStream(closed ? undefined : goalId);
  useGoalChanged(goalId, () => {
    void load(true);
    void loadProgress();
  });
  useReread(
    () => {
      void loadProgress();
      void load(true);
    },
    REFRESH_MS,
    !closed,
  );

  useEffect(() => {
    void loadProgress();
    api.latestPosition().then((r) => setFrom(Number.isFinite(r.latest_position) ? r.latest_position : null), () => setFrom(null));
  }, [loadProgress]);

  // Cards move as the goal's tasks record events: one reload of the progress per burst of events.
  const pending = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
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

  usePageTitle(goal ? goalTitle(goal) : null, "Goal");

  // What a phone's menu item is doing until the service answers: its menu closes on the click, so the header
  // says it in the button's place.
  const [doing, setDoing] = useState<string | null>(null);
  async function doingThen(words: string, action: () => Promise<unknown>) {
    setDoing(words);
    try {
      await action();
    } finally {
      setDoing(null);
    }
  }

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
        `${after === "Nothing changed." ? "That did not happen" : "No answer came back"}: ${errorText(err)}. ` +
          (after === "Nothing changed." ? "Nothing changed. Try again, or fix what the message names first." : after),
      );
    }
  }

  // Save one field the operator edited in place, and show the saved goal. A refusal throws, for the field to show.
  async function saveField(fields: Partial<Goal>) {
    const saving = api.patchGoal(goalId, fields);
    // Improve waits for this, so it reads the description as saved.
    const pending = saving.then((saved) => saved.statement, () => undefined);
    lastSave.current = pending;
    // Once it settles, Improve reads the current statement again, so a later Accept or Undo is not hidden.
    void pending.then(() => {
      if (lastSave.current === pending) lastSave.current = Promise.resolve(undefined);
    });
    const saved = await saving;
    setGoal((now) => (now ? { ...now, ...saved, issues: now.issues } : now));
    goalChanged(goalId);
    // A new label or repos changes which open issues a goal not started yet would take in.
    if ("label" in fields || "repos" in fields) void load();
    // New repos let go of the issues with no task yet in the repos dropped.
    if ("repos" in fields) void loadProgress();
  }

  const issues = useMemo(() => goal?.issues ?? [], [goal]);

  if (!goal && missing) return <NoSuchRecord kind="goal" id={goalId} />;
  if (!goal) return error ? <><PageHeader title="Goal" /><ErrorAlert error={error} /></> : <Center h={240}><Loader /></Center>;
  const open = !goal.ended;
  const status = goalStatus(goal);
  const editable = { goal, readOnly: !open, save: saveField };
  const active = picked ?? openingTab(goal.status);
  shown.current = active;
  const reload = () => void Promise.all([load(), loadProgress()]);
  const tabProps: GoalTabProps = {
    goal, tasks, open, status, progress, spend, taskSteps, spentNow, waiting, states, refreshed, refreshError,
    load, loadProgress, reload, saveField, showSpend: () => goTab("spend"),
  };
  // The tasks the alert above the board already explains (the ones the list of needs asks about), so the
  // standing alert does not list them again.
  const explained = new Set(goalNeeds.flatMap((need) => (need.task_id ? [need.task_id] : [])));
  // What the goal's runs have spent, once the board has added it up: newer than the planner's last look.
  // (spentNow: read with the board, newer than the figure the goal came with.)

  // What the goal was created from, joined as "a and b" or "a, b and c". Empty when none is recorded.
  const sources = (goal.source ?? []).map((x) => x.trim()).filter(Boolean);
  const sourceText = sources.length > 1 ? sources.slice(0, -1).join(", ") + " and " + sources[sources.length - 1] : (sources[0] ?? "");

  // The header's action buttons, best first. On a phone the first few stay in a row and the rest go in a menu.
  const buttons: HeaderButton[] = [];
  for (const move of goal.moves ?? []) {
    const button = MOVE_BUTTONS[move];
    if (move === "raise_budget") buttons.push({ key: move, label: "Raise budget", icon: <IconPlayerPlay size={16} />, own: true, node: <ResumeBudget key={move} goalId={goal.id} goal={goal} onResumed={() => void act(async () => undefined)} /> });
    else if (button) {
      buttons.push({
        key: move,
        label: button.label,
        icon: button.icon,
        run: () => void doingThen(button.doing, () => act(() => api.goalAction(goal.id, button.action))),
        node: (
          <ActionButton key={move} variant={button.variant} leftSection={button.icon} doing={button.doing} run={() => act(() => api.goalAction(goal.id, button.action))}>
            {button.label}
          </ActionButton>
        ),
      });
    }
  }
  if (open) {
    buttons.push({
      key: "change",
      label: "Change goal",
      icon: <IconListCheck size={16} />,
      own: true,
      node: (
        <ChangeGoal
          key="change"
          goalId={goal.id}
          onAddIssues={() => setPicking(true)}
          onSaved={(saved) => {
            setGoal((now) => (now ? { ...now, ...saved, issues: now.issues } : now));
            goalChanged(goal.id);
          }}
        />
      ),
    });
  }
  if (goal.moves?.includes("cancel")) {
    buttons.push({
      key: "cancel",
      label: "Cancel goal",
      icon: <IconX size={16} />,
      own: true,
      node: (
        <CancelGoal
          key="cancel"
          goalId={goal.id}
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
      ),
    });
  }

  return (
    <>
      <PageHeader
        title={<TitleField {...editable} />}
        actions={
          <>
            <RunningTimer goal={goal} />
            {doing && <Group gap={6} aria-live="polite"><Loader size={14} /><Text size="sm">{doing}</Text></Group>}
            {phone ? (
              <Group gap="sm" wrap="wrap" justify="flex-end">
                {buttons.slice(0, PHONE_BUTTONS).map((b) => b.node)}
                {buttons.length > PHONE_BUTTONS && (
                  <Menu position="bottom-end" withinPortal>
                    <Menu.Target>
                      <ActionIcon variant="default" size={44} aria-label="More" title="More"><IconDots size={20} /></ActionIcon>
                    </Menu.Target>
                    <Menu.Dropdown>
                      {buttons.slice(PHONE_BUTTONS).map((b) => (
                        <Menu.Item key={b.key} leftSection={b.icon} onClick={b.run ?? (() => hidden.current[b.key]?.querySelector("button")?.click())}>{b.label}</Menu.Item>
                      ))}
                    </Menu.Dropdown>
                  </Menu>
                )}
                {/* A button with a dialog of its own stays mounted here, out of sight, so its dialog survives the menu closing. */}
                {buttons.slice(PHONE_BUTTONS).filter((b) => b.own).map((b) => (
                  <div key={b.key} hidden ref={(el) => { hidden.current[b.key] = el; }}>{b.node}</div>
                ))}
              </Group>
            ) : (
              buttons.map((b) => b.node)
            )}
          </>
        }
      />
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
                settle={() => lastSave.current}
                onAccept={async (statement) => {
                  const saved = await api.acceptEnrichment(goal.id, statement);
                  setGoal((now) => (now ? { ...now, ...saved, issues: now.issues } : now));
                }}
              />
            )}
            <Group gap="xs"><StatusBadge status={goalBadge(goal)} /><Text size="sm" c="dimmed" ff="monospace">{goal.id}</Text></Group>
          </Stack>
      <WaitsFor goal={goal} />
      <ErrorAlert error={error} />
      <BudgetAlert goal={goal} onResumed={() => void act(async () => undefined)} />
      <GoalStanding standing={goal.standing} explained={explained} needs={goalNeeds} />
      <HealthProblem goal={goal} />
      <GoalChanges changes={goal.changes ?? []} />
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
          if (added.length) sayEach((await api.addIssues(goal.id, added)).said);
          await load();
          await loadProgress();
        }}
      />
      <Tabs
        value={active}
        onChange={(v) => v && goTab(v)}
        keepMounted
        // Not React's Activity: it stops a hidden panel's effects, so its live updates and fetches would stop and start again.
        keepMountedMode="display-none"
        activateTabWithKeyboard={false}
        mt="md"
      >
        <SideScroll chosen={active}>
          <Tabs.List mb="md" aria-label="Goal sections" className="mh-tab-scroll" style={{ flexWrap: "nowrap", overflowX: "auto", overflowY: "hidden" }}>
            {GOAL_TABS.map((t) => <Tabs.Tab key={t.id} value={t.id} rightSection={marks[t.id] ? <NeedMark count={marks[t.id]} /> : undefined}>{t.label}</Tabs.Tab>)}
          </Tabs.List>
        </SideScroll>
        {GOAL_TABS.map((t) => (
          <Tabs.Panel key={t.id} value={t.id}>
            <t.component {...tabProps} />
          </Tabs.Panel>
        ))}
      </Tabs>
    </>
  );
}
