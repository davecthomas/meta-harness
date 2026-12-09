import { OpenHealthButton } from "../admin/OpenHealthButton";
import { useEffect, useState, type ReactNode } from "react";
import { Button, Group, List, Stack, Text } from "@mantine/core";
import { Link, useNavigate } from "react-router-dom";
import { IconCheck, IconGitMerge, IconPlayerPlay, IconRefresh } from "@tabler/icons-react";
import { api, type IssueProgress } from "../../api";
import { ConfirmButton } from "../../components/ConfirmButton";
import { errorText } from "../../components/ReadFailed";
import { ErrorAlert } from "../../components/ui";
import { githubApi } from "../github/api";
import { tasksApi } from "../tasks/api";
import { retryLimit } from "../tasks/Remedies";
import { issueUrl } from "../trackers/refs";
import { reviewLink } from "../tasks/reviewing";
import { ChooseIssues } from "./NotReady";
import { HeldActions } from "./sizing";
import { ActionButton } from "../../components/ActionButton";
import { goalChanged } from "./goalSync";
import { reloadNeeds } from "../overview/needsYou";
import { notMoved } from "../../client";

// The buttons for a need about a task or an issue, from the action the need carries (planner/actions.py decides
// it from the records): a review no fix settled is merged as is or sent back for another fix right here, a
// failed task is retried, a held issue gets the buttons that lift its hold. No status is read here.

const findings = (taskId: string) => `/tasks/${taskId}?tab=reviews`;

// A GitHub connection missing a permission Muxxy asks for: the button opens GitHub's approval page.
export function GrantGitHub() {
  const [error, setError] = useState<Error | null>(null);
  const go = async () => {
    try {
      const { url } = await githubApi.githubConnect();
      setError(null);
      window.location.assign(url);
    } catch (err) {
      setError(err instanceof Error ? err : new Error(String(err)));
    }
  };
  return (
    <Group gap="xs" wrap="wrap">
      <ActionButton size="xs" color="teal" doing="Opening GitHub…" leftSection={<IconCheck size={14} />} run={go}>Give the permission</ActionButton>
      <ErrorAlert error={error} />
    </Group>
  );
}

export function TaskNeedAction({ taskId, action, onDone }: { taskId: string; action: NeedAction | ""; onDone: () => void }) {
  // The task is read only for the spend limit a retry starts from. Which buttons show is the need's action.
  const [limit, setLimit] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    // An answer that comes after the button is gone, or for another task, is dropped.
    let stale = false;
    notMoved(tasksApi.task(taskId)).then((found) => !stale && setLimit(found.max_usd ?? null), () => !stale && setLimit(null));
    return () => {
      stale = true;
    };
  }, [taskId]);
  const open = <Button size="xs" variant="default" component={Link} to={`/tasks/${taskId}`}>Open the task</Button>;
  const run = (act: () => Promise<unknown>) => async () => {
    try {
      await act();
      setError(null);
      onDone();
      // The need is settled. Its button stays busy until every page that lists the needs has read them again,
      // so the press is answered from the click until the need is gone.
      await reloadNeeds();
    } catch (err) {
      setError(errorText(err));
    }
  };
  const merge = (label: string) => (
    <ConfirmButton
      size="xs"
      color="teal"
      label={label}
      title="Merge this pull request?"
      says="The pull request merges once its checks pass. You cannot undo a merge to main from here."
      confirm="Merge"
      leftSection={<IconGitMerge size={14} />}
      onConfirm={run(() => tasksApi.mergeTask(taskId))}
    />
  );
  const retry = (label: string) => (
    <ActionButton size="xs" variant="default" doing="Retrying…" leftSection={<IconRefresh size={14} />} run={run(() => tasksApi.retryTask(taskId, retryLimit({ max_usd: limit }, false)))}>
      {label}
    </ActionButton>
  );
  let buttons;
  switch (action) {
    case "settle_review":
      buttons = (
        <>
          {merge("Merge as is")}
          {retry("Try another fix")}
          <Button size="xs" variant="default" component={Link} to={findings(taskId)}>See the findings</Button>
        </>
      );
      break;
    case "merge":
      buttons = <>{merge("Merge")}<Button size="xs" variant="default" component={Link} to={reviewLink(taskId)}>See the changes</Button></>;
      break;
    case "retry":
      buttons = <>{retry("Retry")}{open}</>;
      break;
    default:
      buttons = open;
  }
  return (
    <Group gap="xs" wrap="wrap">
      {buttons}
      {error && <Text size="xs" c="red">{error}</Text>}
    </Group>
  );
}

// Starts the work of a goal that only planned: the same move as the goal page's Build this plan. A refusal says why
// beside the button.
function BuildPlan({ goalId, onDone, label = "Build this plan", reloads = false }: { goalId: string; onDone: () => void; label?: string; reloads?: boolean }) {
  const [error, setError] = useState<string | null>(null);
  return (
    <Group gap="xs" wrap="wrap">
      <ActionButton
        size="xs"
        color="teal"
        doing="Starting…"
        leftSection={<IconPlayerPlay size={14} />}
        run={async () => {
          try {
            await api.goalAction(goalId, "resume");
            setError(null);
            goalChanged(goalId);
            // The need is settled: every page that lists the needs reads them again.
            if (reloads) await reloadNeeds();
            onDone();
          } catch (err) {
            setError(errorText(err));
          }
        }}
      >
        {label}
      </ActionButton>
      {error && <Text size="xs" c="red" role="alert">{error}</Text>}
    </Group>
  );
}

// Files a System health problem as an issue. A refusal says why beside the button, and the Health page is a link
// away for the rest of the problem.
function FileHealthIssue({ signature, onDone }: { signature: string; onDone: () => void }) {
  const [error, setError] = useState<string | null>(null);
  return (
    <Group gap="xs" wrap="wrap">
      <ActionButton
        size="xs"
        color="teal"
        doing="Filing…"
        run={async () => {
          try {
            await api.fileProblem(signature);
            setError(null);
            onDone();
          } catch (err) {
            setError(errorText(err));
          }
        }}
      >
        File an issue
      </ActionButton>
      {error && (
        <>
          <Text size="xs" c="red">{error}</Text>
          <OpenHealthButton />
        </>
      )}
    </Group>
  );
}

// Fix it, for a high problem filed as an issue: starts a sysadmin goal on that issue. A refusal says why beside it.
// label: File and fix it while the problem has no issue, as the planner says it (health/store.py, fix_label).
function StartHealthGoal({ signature, label, onDone }: { signature: string; label: string; onDone: () => void }) {
  const [error, setError] = useState<string | null>(null);
  return (
    <Group gap="xs" wrap="wrap">
      <ActionButton
        size="xs"
        color="teal"
        doing="Starting…"
        run={async () => {
          try {
            await api.fixProblem(signature);
            setError(null);
            onDone();
          } catch (err) {
            setError(errorText(err));
          }
        }}
      >
        {label}
      </ActionButton>
      {error && (
        <>
          <Text size="xs" c="red">{error}</Text>
          <OpenHealthButton />
        </>
      )}
    </Group>
  );
}

// The buttons that lift what holds an issue (HeldActions draws the ones its hold allows), or its task's.
// fallback: shown until the issue is read, and when it cannot be, so the need always has a button.
export function HeldIssueAction({ goalId, issueRef, action, label, fallback, onDone }: { goalId: string; issueRef: string; action: NeedAction | ""; label: string | null; fallback: ReactNode; onDone: () => void }) {
  const [issue, setIssue] = useState<IssueProgress | null>(null);
  useEffect(() => {
    // An answer that comes after the button is gone is dropped. One with no list of issues shows the fallback.
    let stale = false;
    notMoved(api.goalIssuesChecked(goalId)).then(
      (found) => !stale && setIssue((found?.issues ?? []).find((i) => i.ref === issueRef) ?? null),
      () => !stale && setIssue(null),
    );
    return () => {
      stale = true;
    };
  }, [goalId, issueRef]);
  if (!issue) return <>{fallback}</>;
  if (issue.task_id) return <TaskNeedAction taskId={issue.task_id} action={action} onDone={onDone} />;
  // Not held, or held for nothing there is a choice about: what the update offered.
  if (!issue.held_reason) return <>{fallback}</>;
  // A hold no button of the card's lifts, such as one for a workflow file: the issue's page, where it is edited.
  if (issue.held_buttons && !issue.held_buttons.length) return <>{fallback}</>;
  return <HeldActions goalId={goalId} label={label} issue={issue} onChanged={onDone} />;
}

// What resolves a need: the page's own button for it. Every need has one.
export type NeedAction =
  | "approve_plan" | "accept_fix" | "build_plan" | "merge" | "review" | "open_task" | "raise_budget" | "open_issue" | "fix_setting" | "fix_problem" | "check_events" | "check_health" | "file_health_issue" | "start_health_goal" | "fix_task_policy"
  | "settle_review" | "retry" | "split_or_run" | "fix_plan" | "answer_plan" | "fix_base" | "choose_issues" | "grant_github" | "no_repo_found" | "resume"
  // What lifts each other kind of hold on an issue (planner/actions.py LIFTS).
  | "edit_issue" | "read_then_run" | "remove_or_run" | "plan_or_run" | "do_step";
// changes: for accept_fix, what the planner's fix changes in the plan, a line each.
// changes: a fix's changes as a count for each kind. fixes: why the fix was drafted, each gap with what settles it.
// rerun, link: for fix_base, whether its failed checks can be run again, and the page of the first one.
// search: for fix_problem and check_events, the words the Logs page looks for to show the problem.
// scope, issues: for grant_github, the GitHub permission asked for and the refs of the issues held until it is given.
// signature: for file_health_issue and start_health_goal, the problem its button files or starts a goal for.
export type Need = { what: string; ref: string; action?: NeedAction | ""; task_id?: string; pr_url?: string; changes?: string[]; fixes?: { gap: string; change: string }[]; search?: string; rerun?: boolean; link?: string; scope?: string; issues?: string[]; signature?: string; label?: string };

// Events the goal page listens for, so a need is resolved where it is shown: the plan's approval, and the
// goal's settings (its budget).
export const APPROVE_PLAN = "mh:approve-plan";
// Opens the plan's Plan again, for a plan that cannot be approved as it is.
export const REPLAN = "mh:replan";
export const OPEN_SETTINGS = "mh:open-settings";
export const SHOW_ISSUES = "mh:show-issues";
// Sent once the plan changed from here (a fix accepted or dismissed), so the plan's section reads it again.
export const PLAN_CHANGED = "mh:plan-changed";
// What a link to a goal's page asks it to do on arrival, `?do=`, and the event that does it.
export const DO_BY_EVENT: Record<string, string> = { [APPROVE_PLAN]: "approve", [REPLAN]: "replan", [OPEN_SETTINGS]: "budget", [SHOW_ISSUES]: "issues" };
export const EVENT_BY_DO: Record<string, string> = Object.fromEntries(Object.entries(DO_BY_EVENT).map(([event, name]) => [name, event]));
// Opens the tab a need belongs to on the goal's page, at the need (tabs/needMarks.tsx). Its detail names the
// goal and the need's action.
export const OPEN_NEED = "mh:open-need";
// A link to a goal's page that opens it at a need, `?need=<action>`: the tab the action belongs to.
export const NEED_PARAM = "need";
export function needLink(goalId: string, action: string): string {
  return `/goals/${goalId}?${NEED_PARAM}=${encodeURIComponent(action)}`;
}

// The button for a need shown away from its goal's page: the Overview's Needs you list and the Inbox. Every need
// with an action gets the button that does it, from the one switch below, so no list keeps its own idea of which
// needs have one. Nothing for a need with no action, which its page settles.
export function AwayNeedButton({ need, onDone }: { need: Need & { goal_id?: string; label?: string | null }; onDone: () => void }) {
  if (!need.action) return null;
  return <NeedButton need={need} planning={false} goalId={need.goal_id ?? ""} label={need.label || null} onDone={onDone} away />;
}

// The button that resolves one need, or takes the operator to where they do. Every place the planner asks or
// suggests something shows this one, so a need has the same button wherever it is read.
// planning: the goal is being planned, so a need written before needs had actions, about no issue, is the
// plan's approval.
// away: the button is shown somewhere other than its goal's page (the Overview). What the goal's page does in
// place (its plan's approval, its Plan again, its budget, its issues) is then a link there that opens it.
export function NeedButton({ need, planning, goalId, label, onDone, away = false }: { need: Need; planning: boolean; goalId: string; label: string | null; onDone: () => void; away?: boolean }) {
  const changed = () => {
    window.dispatchEvent(new CustomEvent(PLAN_CHANGED));
    onDone();
  };
  const navigate = useNavigate();
  // On the goal's page a press sends its event; away from it, the same press opens the page with that event
  // sent on arrival (GoalPage reads `do`).
  // The plan's approval and its Plan again are done on the plan's own page, wherever the button is shown.
  const send = (name: string) => () => {
    if (name === APPROVE_PLAN || name === REPLAN) return void navigate(`/goals/${goalId}/plan?do=${DO_BY_EVENT[name]}`);
    void (away ? navigate(`/goals/${goalId}?do=${DO_BY_EVENT[name]}`) : window.dispatchEvent(new CustomEvent(name)));
  };
  // Opens the need's own tab at the need: in place on its goal's page, by a link from anywhere else.
  const openNeed = (action: NeedAction) => () => {
    void (away ? navigate(needLink(goalId, action)) : window.dispatchEvent(new CustomEvent(OPEN_NEED, { detail: { goalId, action } })));
  };
  const task = need.task_id ?? "";
  const action = need.action || (planning && !need.ref ? "approve_plan" : "");
  switch (action) {
    case "approve_plan":
      return <Button size="xs" color="teal" leftSection={<IconCheck size={14} />} onClick={send(APPROVE_PLAN)}>Approve the plan</Button>;
    case "fix_plan":
      return <Button size="xs" variant="default" leftSection={<IconRefresh size={14} />} onClick={send(REPLAN)}>Plan again</Button>;
    case "build_plan":
      return <BuildPlan goalId={goalId} onDone={onDone} />;
    // A goal that waits for a goal that stopped: its Start ends the wait.
    case "resume":
      return <BuildPlan goalId={goalId} onDone={onDone} label="Start now" reloads />;
    case "answer_plan":
      // The question and its answers are on the Plan tab: a planned task would loosen a check, a limit or a review.
      return <Button size="xs" color="orange" component={Link} to={`/goals/${goalId}/plan`}>Answer the plan's question</Button>;
    case "accept_fix":
      return (
        <Group gap="xs" wrap="nowrap">
          <ConfirmButton
            size="xs"
            color="teal"
            label="Update the plan"
            title="Update the plan with the planner's fix?"
            says={
              <Stack gap={4}>
                <Text size="sm">The fix becomes the plan's next version. You still approve the plan before any task runs.</Text>
                <List size="sm" spacing={2}>{(need.changes ?? []).map((line) => <List.Item key={line}>{line}</List.Item>)}</List>
              </Stack>
            }
            confirm="Accept"
            leftSection={<IconCheck size={14} />}
            onConfirm={async () => {
              await api.acceptFix(goalId);
              changed();
            }}
          />
          <ActionButton
            size="xs"
            variant="default"
            color="gray"
            doing="Dismissing…"
            run={async () => {
              await api.dismissFix(goalId);
              changed();
            }}
          >
            Dismiss
          </ActionButton>
        </Group>
      );
    // A need about a task gets the buttons its task's state calls for now (needActions.tsx): merge or try
    // another fix on a review no fix settled, retry a failed task, and none once it is under way again.
    case "merge":
    case "review":
    case "settle_review":
    case "retry":
    case "open_task":
      return task ? <TaskNeedAction taskId={task} action={action} onDone={onDone} /> : <Button size="xs" variant="default" onClick={send(SHOW_ISSUES)}>Show the goal's issues</Button>;
    // An issue held for something a person lifts: the buttons its hold allows, read from the issue as it is now.
    case "split_or_run":
    case "edit_issue":
    case "read_then_run":
    case "remove_or_run":
    case "plan_or_run":
    case "do_step": {
      const issues = <Button size="xs" variant="default" onClick={send(SHOW_ISSUES)}>Show the goal's issues</Button>;
      return need.ref ? <HeldIssueAction goalId={goalId} issueRef={need.ref} action={action} label={label} fallback={issues} onDone={onDone} /> : issues;
    }
    // Issues that are not in the status their project needs: which of them to include anyway.
    case "choose_issues":
      return <ChooseIssues goalId={goalId} onDone={onDone} />;
    case "grant_github":
      return <GrantGitHub />;
    // No repo fit the goal: its Repos field, on the Settings tab.
    case "no_repo_found":
      return <Button size="xs" variant="default" onClick={openNeed("no_repo_found")}>Choose the repos</Button>;
    case "raise_budget":
      return <Button size="xs" variant="default" onClick={openNeed("raise_budget")}>Raise the budget</Button>;
    // A base branch that fails its checks: run them again when they are the code host's, or start the task
    // that fixes it.
    case "fix_base":
      return (
        <Group gap="xs">
          {need.rerun && (
            <ActionButton
              size="xs"
              color="teal"
              leftSection={<IconRefresh size={14} />}
              doing="Rerunning…"
              run={async () => {
                await api.rerunBase(goalId);
                onDone();
              }}
            >
              Rerun checks
            </ActionButton>
          )}
          <ActionButton
            size="xs"
            color="teal"
            variant={need.rerun ? "default" : "filled"}
            leftSection={<IconCheck size={14} />}
            doing="Starting the fix…"
            run={async () => {
              await api.fixBase(goalId);
              onDone();
            }}
          >
            Fix it
          </ActionButton>
          {need.link && <Button size="xs" variant="default" component="a" href={need.link} target="_blank" rel="noreferrer">Open the check</Button>}
        </Group>
      );
    // A service's setting that fell back to its default: the logs name it, the value and how to fix it.
    case "fix_setting":
      return <Button size="xs" variant="default" component={Link} to="/sysadmin/logs">Open the logs</Button>;
    // System health's high problems, or a problem with Muxxy's own systems: decided on the Health page.
    case "check_health":
      return <OpenHealthButton />;
    // A high defect System health suggests: filed as an issue in the System health settings' tracker.
    case "file_health_issue":
      return <FileHealthIssue signature={need.signature ?? ""} onDone={onDone} />;
    // A high defect filed as an issue: a sysadmin goal starts on the issue.
    case "start_health_goal":
      return <StartHealthGoal signature={need.signature ?? ""} label={need.label || "Fix it"} onDone={onDone} />;
    // The task policy keeps no task slot for System health's goals: set system_parallel there.
    case "fix_task_policy":
      return <Button size="xs" variant="default" component={Link} to="/config?kind=task_policy">Open the task policy</Button>;
    // The event service could not be read, so what the services reported is not known: the logs, at the planner's
    // warning. fix_problem is no longer served (a logged problem is on the Health page) and goes once no planner
    // that serves it is running.
    case "check_events":
    case "fix_problem":
      return <Button size="xs" variant="default" component={Link} to={`/sysadmin/logs?minutes=1440${need.search ? `&q=${encodeURIComponent(need.search)}` : ""}`}>Open the logs</Button>;
    default: {
      const url = need.ref ? issueUrl(need.ref) : null;
      const open = url ? (
        <Button size="xs" variant="default" component="a" href={url} target="_blank" rel="noreferrer">Open the issue</Button>
      ) : (
        <Button size="xs" variant="default" onClick={send(SHOW_ISSUES)}>Show the goal's issues</Button>
      );
      // A need about an issue reads the issue as it is now, whatever the update said when it was written: a
      // held one is split or run as one right here, one with a task gets its task's buttons.
      return need.ref ? <HeldIssueAction goalId={goalId} issueRef={need.ref} action={action} label={label} fallback={open} onDone={onDone} /> : open;
    }
  }
}
