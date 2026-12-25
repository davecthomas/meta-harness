import { type ReactNode, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { READS_AGAIN, readNow, useData, useDataEach } from "../../data";
import { Refreshing } from "../../components/Refreshing";
import { useNavigate, useParams, useSearchParams } from "react-router-dom";
import { ActionIcon, Button, Center, Group, Loader, Menu, Stack, Tabs, Text } from "@mantine/core";
import { IconArrowBackUp, IconDownload, IconDots, IconListCheck, IconPlayerPause, IconPlayerPlay, IconX } from "@tabler/icons-react";
import { GoalChanges } from "./GoalChanges";
import { GOAL_TABS, openingTab, type GoalTabProps } from "./tabs";
import { NeedMark, needTab, useTabNeeds } from "./tabs/needMarks";
import { STEP_EVENTS } from "../tasks/path";
import { goalTypeTitle } from "./SpecField";
import { api, trackerTitle, goalLabel, goalStatus, goalTitle, type Goal, type GoalMove, type IssueLink as Issue, type IssueProgress, type LabelIssue, type MhEvent, type Task } from "../../api";
import { goalSource } from "../trackers/refs";
import { RunningTimer } from "./RunningTimer";
import { WatchLine } from "./WatchLine";
import { planningOf } from "./watch";
import { CancelGoal } from "./CancelGoal";
import { StopGoal } from "./StopGoal";
import { STOP_ICONS } from "./stopIcons";
import { NoSuchRecord, readNotFound } from "../../components/NoSuchRecord";
import { WaitsFor } from "./WaitsFor";
import { GoalStanding } from "./GoalStanding";
import { StageLine } from "./StageLine";
import { HealthProblem } from "./HealthProblem";
import { useGoalNeeds } from "../overview/needsYou";
import { headerMoves } from "./needOwners";
import { goalBadge } from "../../components/Outside";
import { SideScroll } from "../../components/SideScroll";
import { ActionMenu } from "../../components/ActionMenu";
import { CommandButton } from "../../components/CommandButton";
import { buttonLabel, described, type Sends } from "../../commands";
import { GOAL } from "./goalCommands";
import { EVENT_BY_DO, NEED_KEY_PARAM, NEED_PARAM } from "./needActions";
import { OPEN_SETTINGS, SHOW_ISSUES } from "./PlannerUpdates";
import { BudgetAlert, ResumeBudget } from "./budget";
import { DescriptionField, ImproveLink, TitleField } from "./GoalFields";
import { ErrorAlert, PageHeader, StatusBadge, usePageTitle, usePhone } from "../../components/ui";
import type { Run } from "../../action";
import { useSent } from "./useSent";
import { may } from "./moves";
import { Holds, Offered } from "../../access";
import { spendHidden } from "./goalCost";
import { useOpeningTab } from "./lastTab";

// How the note of a refresh that failed starts, so the next one that works can take it away.
const REFRESH_FAILED = "The goal could not be refreshed";

// The command each served goal move's button runs (goalCommands.ts), under the command's label; raise_budget, stop,
// cancel_tasks and cancel have dialogs of their own. doing: what the button says from the click until the service answers.
const MOVE_BUTTONS: Partial<Record<GoalMove, { command: Sends<"goalAction"> | Sends<"nextStage">; doing: string; icon: ReactNode; variant?: string }>> = {
  build: { command: GOAL.build, doing: "Starting…", icon: <IconPlayerPlay size={16} /> },
  improve_document: { command: GOAL.improve_document, doing: "Starting…", icon: <IconPlayerPlay size={16} /> },
  plan_document: { command: GOAL.plan_document, doing: "Starting…", icon: <IconPlayerPlay size={16} /> },
  plan_build_document: { command: GOAL.plan_build_document, doing: "Starting…", icon: <IconPlayerPlay size={16} /> },
  start: { command: GOAL.start, doing: "Starting…", icon: <IconPlayerPlay size={16} /> },
  resume: { command: GOAL.resume, doing: "Resuming…", icon: <IconPlayerPlay size={16} /> },
  reopen: { command: GOAL.reopen, doing: "Reopening…", icon: <IconArrowBackUp size={16} /> },
  sweep: { command: GOAL.sweep, doing: "Checking…", icon: <IconDownload size={16} /> },
  pause: { command: GOAL.pause, doing: "Pausing…", icon: <IconPlayerPause size={16} />, variant: "default" },
};

// The tab each ?do= link opens: the one that holds what it asks for.
const TAB_BY_DO: Record<string, string> = { approve: "plan", replan: "plan", budget: "settings", issues: "work" };

// What a link can ask for on arrival. Each one's tab is shown while it is in the address, over ?tab=. A need's key
// goes with its need: it names the card the need's tab opens at.
const ARRIVAL_PARAMS = ["do", NEED_PARAM, NEED_KEY_PARAM];

// One of the header's action buttons. send: what its menu item sends on a phone, and doing: what the menu's button
// says until the page shows the result. own: it has a dialog of its own, so the menu item presses the button itself (Change goal opens its page that way).
type HeaderButton = { key: string; label: string; icon: ReactNode; node: ReactNode; send?: (run: Run) => Promise<unknown>; doing?: string; own?: boolean };

// How many action buttons stay in the header's row on a phone; the rest go behind the "More" button.
const PHONE_BUTTONS = 2;

export function GoalPage() {
  const phone = usePhone();
  const hidden = useRef<Record<string, HTMLDivElement | null>>({});
  const { goalId = "" } = useParams();
  const navigate = useNavigate();
  // The goal, its tasks and its issues, read through the store. Whatever changes them (an action here, the planner,
  // a run, another operator), the store reads again, for every part of the page together: the goal's events and
  // its tasks' come in the console's one stream of changes.
  const goalRead = useData(api.goal(goalId));
  const goal: (Goal & { issues: Issue[] }) | null = goalRead.data;
  const missing = readNotFound(goalRead);
  const tasksRead = useData(api.tasks({ goalId }, 0, 1000));
  const tasks = useMemo<Record<string, Task>>(() => Object.fromEntries((tasksRead.data?.items ?? []).map((t) => [t.id, t])), [tasksRead.data]);
  // For a goal not started yet: its label's open issues, read but not taken in, so the operator sees what Start runs.
  const unstarted = goal && goalStatus(goal) === "not_started" && goal.label ? goal : null;
  const labelReads = useDataEach(unstarted ? unstarted.repos.map((repo) => api.labelIssues(repo, unstarted.label!, goalSource(unstarted))) : []);
  const waiting = useMemo<(LabelIssue & { repo: string })[] | null>(
    () => (unstarted && labelReads.every((read) => read.data) ? labelReads.flatMap((read, i) => read.data!.map((issue) => ({ ...issue, repo: unstarted.repos[i] }))) : null),
    [unstarted, labelReads],
  );
  // The issues a cancel could not close, said while the goal stays ended. Each cancel sets it again.
  const [leftOpen, setLeftOpen] = useState<string | null>(null);
  // Why the latest read of what the page shows failed, when it did: the page keeps what it shows and says so.
  const unread = goalRead.error ?? tasksRead.error ?? labelReads.find((read) => read.error)?.error ?? null;
  // Each issue's progress, for the board.
  const progressRead = useData(api.goalIssuesChecked(goalId));
  const progress: IssueProgress[] | null = progressRead.data?.issues ?? null;
  const ownTasks: IssueProgress[] | undefined = progressRead.data?.own_tasks;
  // What each task's runs spent and the goal's total, from the one place that adds it up: the same read as the
  // goal's Spend window, so the board, the budget line and that window never disagree. It is read once the goal
  // has any task. A planning task belongs to no issue, and its runs count too: a goal that only planned showed
  // $0 after them. Until the read answers, the budget line shows the figure the goal came with.
  // A teammate's goal whose spend is its owner's alone (spendHidden) is not read for it, and its page has no Spend tab.
  const costRead = useData(tasksRead.data?.items.length && goalRead.data && !spendHidden(goalRead.data) ? api.goalSpend(goalId) : null);
  const spend = useMemo(() => Object.fromEntries((costRead.data?.tasks ?? []).map((task) => [task.task_id, Number(task.usd) || 0])), [costRead.data]);
  const spentNow = costRead.data ? Number(costRead.data.usd) || 0 : undefined;
  // Each running task's recorded steps, for the board's line that says what it is doing now: read again each time
  // the issues are, beside them, so the board shows without this line if the read is slow or fails.
  const [taskSteps, setTaskSteps] = useState<Record<string, MhEvent[]>>({});
  const running = [...(progress ?? []), ...(ownTasks ?? [])].filter((i) => i.task_id && i.at_work).map((i) => i.task_id!).join(",");
  useEffect(() => {
    if (!running) return void setTaskSteps({});
    let current = true;
    api.taskEvents(running.split(","), STEP_EVENTS).then((found) => {
      if (!current) return;
      const by: Record<string, MhEvent[]> = {};
      for (const e of found) if (e.task_id) (by[e.task_id] ??= []).push(e);
      setTaskSteps(by);
    }, () => undefined);
    return () => {
      current = false;
    };
  }, [running, progressRead.readAt]);
  // The selected tab is the address's ?tab=<id>, so a link, a reload, Back and Forward open it. Without a known one
  // the goal opens on the tab it was left on, else on the one its status names (lastTab.ts), and nothing is written
  // to the address for that.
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
  // Every tab change starts here. It also drops what a link asked for on arrival (?do=, ?need=, ?key=), whose tab would
  // otherwise beat the one picked: a tab the person picks shows at once, and what the link asked is not done.
  const goTab = useCallback((id: string, replace = false) => {
    if (shown.current === id) return;
    if (shown.current) scrolls.current[shown.current] = window.scrollY;
    shown.current = id;
    setSearchRef.current((now) => {
      const next = new URLSearchParams(now);
      for (const arrival of ARRIVAL_PARAMS) next.delete(arrival);
      next.set("tab", id);
      return next;
    }, { replace });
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
  // shown, and then ?do= is taken off the address, so a reload does not do it again. Other values stay. A tab the
  // person picks first takes ?do= off too (goTab), and the action is not done.
  const arrived = goal?.id === goalId;
  const planning = goal ? planningOf(goal) : false;
  const tabs = GOAL_TABS.filter((t) => t.id !== "spend" || !goal || !spendHidden(goal));
  const has = (id: string) => tabs.some((t) => t.id === id);
  // The status's tab is chosen once per goal, from the first row shown for it, and never follows the row after that.
  const opening = useOpeningTab(goalId, picked && has(picked) ? picked : null, arrived && goal ? openingTab(goal.status) : undefined, has);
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
  // When the board last reread its issues, and why its latest reread failed, if it did.
  const refreshed = progressRead.readAt;
  const refreshError = progressRead.error;
  // For a goal no sweep covers: when its issues' states were read from GitHub, and whether every one was.
  const checked = progressRead.data;
  const states = checked?.states_checked_at ? { at: checked.states_checked_at, complete: checked.states_complete !== false } : null;

  // Reads the goal and its tasks again, or its issues: for a tab that did something no send of its own describes.
  const load = useCallback(async () => {
    await Promise.all([readNow(api.goal(goalId)), readNow(api.tasks({ goalId }, 0, 1000))]);
  }, [goalId]);
  const loadProgress = useCallback(() => readNow(api.goalIssuesChecked(goalId)), [goalId]);

  // An unknown goal's page is NoSuchRecord's, which sets its own title: this page passes no kind, so "Goal · Muxxy"
  // does not replace it.
  usePageTitle(goal ? goalTitle(goal) : null, !goal && missing ? undefined : "Goal");

  // What the phone's menu item picked last says it is doing: the menu closes on the pick, so its button says it
  // until the page shows the result (ActionMenu).
  const [menuDoing, setMenuDoing] = useState("");
  const saver = useSent();

  // Save one field the operator edited in place, and show the saved goal. A refusal throws, for the field to show.
  async function saveField(fields: Partial<Goal>) {
    const saving = saver.send(api.patchGoal(goalId, fields));
    // Improve waits for this, so it reads the description as saved.
    const pending = saving.then((saved) => saved.statement, () => undefined);
    lastSave.current = pending;
    // Once it settles, Improve reads the current statement again, so a later Accept or Undo is not hidden.
    void pending.then(() => {
      if (lastSave.current === pending) lastSave.current = Promise.resolve(undefined);
    });
    // The store reads the goal again, and with a new label or repos, the open issues it would take in.
    await saving;
  }


  if (!goal && missing) return <NoSuchRecord kind="goal" id={goalId} />;
  if (!goal) return goalRead.error ? <><PageHeader title="Goal" /><ErrorAlert error={`${REFRESH_FAILED}: ${goalRead.error}`} next={READS_AGAIN} /></> : <Center h={240}><Loader /></Center>;
  const open = !goal.ended;
  // Whether the person viewing the goal may change it now, which its row says (moves.ts): false once it has ended,
  // and on another user's goal a sysadmin reads.
  const changes = may(goal, "change");
  const status = goalStatus(goal);
  const editable = { goal, readOnly: !changes, save: saveField };
  const active = picked && has(picked) ? picked : (opening ?? openingTab(goal.status));
  shown.current = active;
  const reload = () => void Promise.all([load(), loadProgress()]);
  const tabProps: GoalTabProps = {
    goal, tasks, open, changes, followUp: may(goal, "follow_up"), status, progress, ownTasks, spend, taskSteps, spentNow, waiting, states, refreshed, refreshError,
    load, loadProgress, reload, saveField, showSpend: () => goTab("spend"),
  };
  // What the goal's runs have spent, once the board has added it up: newer than the planner's last look.
  // (spentNow: read with the board, newer than the figure the goal came with.)

  // What the goal was created from, joined as "a and b" or "a, b and c". Empty when none is recorded.
  // A document goal's source is the document's name: Overview names that path once, as the link that opens it.
  // With the goal's type shown, a source that only repeats it (the document, the prompt, the pull request) is left out.
  const typeTitle = goal.type ? goalTypeTitle(goal.type, goal.stop, goal.stages) : null;
  const repeats = typeTitle ? ["the document", "prompt", "pull request"] : [];
  const sources = (goal.source ?? []).map((x) => x.trim()).filter(Boolean).map((x) => (goal.spec && x === goal.spec.name.trim() ? "the document" : x)).filter((x) => !repeats.includes(x));
  const sourceText = sources.length > 1 ? sources.slice(0, -1).join(", ") + " and " + sources[sources.length - 1] : (sources[0] ?? "");
  const summary = "Goal summary" + (typeTitle ? " - " + typeTitle : "");

  // The header's action buttons, best first. On a phone the first few stay in a row and the rest go in a menu. A move
  // a listed need offers is drawn with that need, at the top of the page, and not here too (needOwners.ts).
  const buttons: HeaderButton[] = [];
  for (const move of headerMoves(goal.moves ?? [], goalNeeds)) {
    const button = MOVE_BUTTONS[move];
    if (move === "raise_budget") buttons.push({ key: move, label: buttonLabel(GOAL.raise_budget), icon: <IconPlayerPlay size={16} />, own: true, node: <ResumeBudget key={move} goalId={goal.id} goal={goal} /> });
    else if (move === "stop" || move === "cancel_tasks") buttons.push({ key: move, label: buttonLabel(GOAL[move]), icon: STOP_ICONS[move], own: true, node: <StopGoal key={move} goalId={goal.id} move={move} /> });
    else if (button) {
      // The send says what it changes: the store reads the goal, its issues and the rest again before the control
      // lets go. A failure reaches the control's own useAction, which says it under the control.
      const given = { goal: goal.id };
      buttons.push({
        key: move,
        label: buttonLabel(button.command),
        icon: button.icon,
        send: (run: Run) => run(described(button.command, given)),
        doing: button.doing,
        node: <CommandButton key={move} command={button.command} given={given} variant={button.variant} leftSection={button.icon} doing={button.doing} />,
      });
    }
  }
  if (changes) {
    buttons.push({
      key: "change",
      label: buttonLabel(GOAL.change),
      icon: <IconListCheck size={16} />,
      own: true,
      node: (
        <Button key="change" variant="default" onClick={() => navigate(`/goals/${goal.id}/change`)} leftSection={<IconListCheck size={16} />}>{buttonLabel(GOAL.change)}</Button>
      ),
    });
  }
  if (may(goal, "cancel")) {
    buttons.push({
      key: "cancel",
      label: buttonLabel(GOAL.cancel),
      icon: <IconX size={16} />,
      own: true,
      node: (
        <CancelGoal
          key="cancel"
          goalId={goal.id}
          createdIssues={!!goal.planned && !!goal.plan_approved_at}
          tracker={trackerTitle(goal.tracker ?? "github")}
          onCancel={async (run, closeIssues) => {
            const left = (await run(described(closeIssues ? GOAL.cancel_closing : GOAL.cancel, { goal: goal.id }))).issues?.errors ?? [];
            // The goal is canceled all the same: say which of its issues are still open, and why.
            setLeftOpen(left.length ? `The goal is canceled, and ${left.length === 1 ? "one of its issues" : `${left.length} of its issues`} could not be closed: ${left.join("; ")}. Close ${left.length === 1 ? "it" : "them"} in ${trackerTitle(goal.tracker ?? "github")}.` : null);
          }}
        />
      ),
    });
  }

  // Every shared control on the page reads the viewer's level for the goal (access.ts Holds), so one who may only
  // read it is drawn none, and a line says who can change it. The header's buttons are the moves the server serves
  // the viewer, drawn all the same (Offered), such as a sysadmin's Stop on another user's goal.
  return (
    <Holds goal={goal}>
      <PageHeader
        title={<TitleField {...editable} />}
        actions={
          <Offered>
            <Refreshing on={goalRead.refreshing} />
            <RunningTimer goal={goal} />
            {phone ? (
              <Group gap="sm" wrap="wrap" justify="flex-end">
                {buttons.slice(0, PHONE_BUTTONS).map((b) => b.node)}
                {buttons.length > PHONE_BUTTONS && (
                  <ActionMenu
                    position="bottom-end"
                    withinPortal
                    target={(busy) =>
                      busy ? (
                        <Button variant="default" h={44} disabled aria-busy leftSection={<Loader size={14} />}>{menuDoing}</Button>
                      ) : (
                        <ActionIcon variant="default" size={44} aria-label="More" title="More"><IconDots size={20} /></ActionIcon>
                      )
                    }
                  >
                    {(pick) =>
                      buttons.slice(PHONE_BUTTONS).map((b) => {
                        const { send } = b;
                        const press = send ? () => { setMenuDoing(b.doing ?? ""); pick(send); } : () => hidden.current[b.key]?.querySelector("button")?.click();
                        return <Menu.Item key={b.key} leftSection={b.icon} onClick={press}>{b.label}</Menu.Item>;
                      })
                    }
                  </ActionMenu>
                )}
                {/* A button with a dialog of its own stays mounted here, out of sight, so its dialog survives the menu closing. */}
                {buttons.slice(PHONE_BUTTONS).filter((b) => b.own).map((b) => (
                  <div key={b.key} hidden ref={(el) => { hidden.current[b.key] = el; }}>{b.node}</div>
                ))}
              </Group>
            ) : (
              buttons.map((b) => b.node)
            )}
          </Offered>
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
              title={sourceText ? summary + " - Created from " + sourceText : typeTitle ? summary : undefined}
              style={{ letterSpacing: 0.4, overflowWrap: "anywhere" }}
            >
              {summary}
              {sourceText && (
                <>
                  {" - Created from "}
                  {/* The source is shown as it was recorded: a label keeps its case. */}
                  <span style={{ textTransform: "none" }}>{sourceText}</span>
                </>
              )}
            </Text>
            <DescriptionField goal={goal} readOnly={!changes} />
            {/* A pull request goal's words are locked: it plans nothing, so there is nothing for AI to improve. */}
            {changes && !goal.pull_request && <ImproveLink goal={goal} />}
            <Group gap="xs"><StatusBadge status={goalBadge(goal)} label={goalLabel(goal, goalBadge(goal))} /><Text size="sm" c="dimmed" ff="monospace">{goal.id}</Text></Group>
            <StageLine goal={goal} />
          </Stack>
      <WatchLine goal={goal} changes={changes} onChanged={reload} />
      <WaitsFor goal={goal} />
      {/* Only while the goal stays ended, as the planner serves it. A reload closes no issue: the alert says where
          to close them, and offers no Reload. */}
      {!open && <ErrorAlert error={leftOpen} retry={false} />}
      <ErrorAlert error={unread && `${REFRESH_FAILED}: ${unread}`} next={READS_AGAIN} />
      <BudgetAlert goal={goal} onResumed={() => undefined} />
      <GoalStanding standing={goal.standing} needs={goalNeeds} goalId={goal.id} label={goal.label ?? null} />
      <HealthProblem goal={goal} />
      <GoalChanges changes={goal.changes ?? []} />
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
            {tabs.map((t) => <Tabs.Tab key={t.id} value={t.id} rightSection={marks[t.id] ? <NeedMark count={marks[t.id]} /> : undefined}>{t.label}</Tabs.Tab>)}
          </Tabs.List>
        </SideScroll>
        {tabs.map((t) => (
          <Tabs.Panel key={t.id} value={t.id}>
            <t.component {...tabProps} />
          </Tabs.Panel>
        ))}
      </Tabs>
    </Holds>
  );
}
