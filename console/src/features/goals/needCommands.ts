import { buttonLabel, bind, opens, type Asks, type Command, type Given, type Runs, type Sends } from "../../commands";
import { HEALTH, healthTarget } from "../admin/healthCommands";
import { SCALE, askedToRaise } from "../admin/scaleCommands";
import { REMOVE_ONE, addWords, raiseWords } from "../admin/serverWords";
import type { NeedsYouItem } from "../overview/needsYou";
import { retryLimit } from "../tasks/Remedies";
import { TASK } from "../tasks/taskCommands";
import { issueUrl } from "../trackers/refs";
import { changeLink } from "./changeLink";
import { GOAL } from "./goalCommands";
import { REPLACE_MODEL, deploymentPage, needLink } from "./needLink";
import { stopsOf } from "./needOwners";
import { PLAN } from "./planCommands";

// Each item of the needs list as a command: the first button NeedButton shows for it away from its goal's page
// (needActions.tsx), under that button's label. The planner decides what needs a person and which action each
// need carries (planner/needs.py); this says only what that action's first button opens or sends, so a caller
// with no button to press, such as the palette, runs the same thing. A first button that runs a goal's, a task's
// or a System health problem's command is that command, for what the need is about (forGoal, forTask,
// forProblem), so its send and its question are said once.
// needCommands.test.tsx draws NeedButton for every action and fails when its first button and the command here
// differ in label, page or send.
//
// A button that opens a form or leaves for another site has no one send: Choose issues, and Give the
// permission, which goes to GitHub. Its command opens the goal at the need, where the button is. The buttons
// the planner serves for a held issue (sizing.tsx heldButtons) come from a read of the issue, so the command for
// such a need shows the goal's issues, as NeedButton does until that read lands.

type Needed = NonNullable<Given["need"]>;

// The need a command was given. A command here runs only for an item of the needs list.
function need(given: Given): Needed {
  if (!given.need) throw new Error("A command for a need ran without the need.");
  return given.need;
}
const goal = (given: Given) => need(given).goal_id ?? "";
const task = (given: Given) => need(given).task_id ?? "";
// The page a need of the deployment is about.
const atDeployment = (given: Given) => deploymentPage(need(given));
// The goal's page, open at the need: the tab it belongs to, at its own card.
const atNeed = (action: string) => (given: Given) => needLink(goal(given), action, need(given).key);

function forNeed(name: string, label: string, says: string, runs: Runs, asks?: Asks): Command {
  return { id: `needs.${name}`, label, says, takes: ["need"], changes: "send" in runs, asks, runs };
}

// The words the need's button has for a command, when they are not the command's own.
type Worded = { label?: string; says?: string };

// A command as a need's: the same send, question and optional arguments, for what the need is about (about).
function asNeed(name: string, command: Sends, about: (given: Given) => Given, named: Worded): Command {
  const runs: Runs = { send: command.runs.send, described: (given) => command.runs.described(about(given)) };
  return { ...forNeed(name, named.label ?? buttonLabel(command), named.says ?? command.says, runs, command.asks), may: command.may };
}

// A goal's command, for the goal the need is about.
const forGoal = (name: string, command: Sends, named: Worded = {}) => asNeed(name, command, (given) => ({ goal: goal(given) }), named);
// A task's command, for the need's task, with the spend limit a retry sends from the task's row (retryLimit).
// None: the task keeps its own.
const forTask = (name: string, command: Sends, named: Worded = {}) => asNeed(name, command, (given) => ({ task: task(given), amount: given.amount }), named);
// A System health problem's command, for the problem the need names.
const forProblem = (name: string, command: Sends, named: Worded = {}) => asNeed(name, command, (given) => healthTarget(need(given)), named);

// One command for each first button. Two needs may share one, such as Raise the budget.
export const NEED = {
  approve_plan: forNeed("approve_plan", "Approve the plan", "Opens the plan, where you approve it.", opens((given) => `/goals/${goal(given)}/plan?do=approve`)),
  plan_again: forNeed("plan_again", "Plan again", "Opens the plan, where you ask for a new one.", opens((given) => `/goals/${goal(given)}/plan?do=replan`)),
  build_plan: forGoal("build_plan", GOAL.build),
  finish_goal: forGoal("finish_goal", GOAL.finish),
  improve_document: forGoal("improve_document", GOAL.improve_document),
  plan_document: forGoal("plan_document", GOAL.plan_document),
  improve_again: forNeed("improve_again", "Open the document's fix", "Opens the goal at its document's fix, where you run it again, review the document again or accept it as it is.", opens(atNeed("improve_again"))),
  review_document: forNeed("review_document", "Open the findings", "Opens the goal at its document's findings, where you review it again or accept it as it is.", opens(atNeed("review_document"))),
  answer_document: asNeed("answer_document", GOAL.choose_answer, (given) => ({ goal: goal(given), finding: need(given).question?.finding, option: need(given).question?.buttons[0]?.option }), {}),
  write_answer: forNeed("write_answer", "Answer the document's question", "Opens the goal at its document's question, where you type the answer.", opens(atNeed("answer_document"))),
  start_now: forGoal("start_now", GOAL.start, { label: "Start now", says: "Starts the goal now, without the goal it waits for." }),
  open_awaited: forNeed("open_awaited", "Open the goal it waits for", "Opens the goal this one waits for, which has stopped.", opens((given) => `/goals/${need(given).awaited_id || goal(given)}`)),
  answer_plan: forNeed("answer_plan", "Answer the plan's question", "Opens the plan, where its question and the answers are.", opens((given) => `/goals/${goal(given)}/plan`)),
  add_waited: asNeed("add_waited", PLAN.add_waited, (given) => ({ goal: goal(given), issue: need(given).ref }), {}),
  start_without: asNeed("start_without", PLAN.start_without, (given) => ({ goal: goal(given), issue: need(given).ref }), {}),
  accept_fix: forGoal("accept_fix", PLAN.accept_fix),
  merge: forTask("merge", TASK.merge),
  merge_as_is: forTask("merge_as_is", TASK.merge, { label: "Merge as is", says: "Merges the task's pull request as it is, with what its fix rounds left unfixed." }),
  retry: forTask("retry", TASK.retry, { says: "Runs the failed task again." }),
  reopen_pull_request: forTask("reopen_pull_request", TASK.reopen_pull_request),
  open_task: forNeed("open_task", "Open the task", "Opens the task's page.", opens((given) => `/tasks/${task(given)}`)),
  show_issues: forNeed("show_issues", "Show the goal's issues", "Opens the goal at its issues.", opens((given) => `/goals/${goal(given)}?do=issues`)),
  choose_issues: forNeed("choose_issues", "Choose issues", "Opens the goal, where you choose which issues that are not ready to include.", opens(atNeed("choose_issues"))),
  grant_github: forNeed("grant_github", "Give the permission", "Opens the goal, where you give Muxxy the GitHub permission it asks for.", opens(atNeed("grant_github"))),
  open_github_app: forNeed("open_github_app", "Open the GitHub App", "Opens the GitHub App's page on GitHub.", opens((given) => need(given).link ?? "")),
  choose_repos: forNeed("choose_repos", "Choose the repos", "Opens the page where you change the goal's repos.", opens((given) => changeLink(goal(given), 2))),
  raise_budget: forNeed("raise_budget", "Raise the budget", "Opens the goal's spend, where you raise its budget.", opens(atNeed("raise_budget"))),
  rerun_base: forGoal("rerun_base", GOAL.rerun_base),
  fix_base: forGoal("fix_base", GOAL.fix_base),
  raise_check_limit: forGoal("raise_check_limit", GOAL.raise_check_limit),
  open_logs: forNeed("open_logs", "Open the logs", "Opens the logs at what the need is about.", opens(atDeployment)),
  open_health: forNeed("open_health", "Open Muxxy Health", "Opens the Muxxy Health page.", opens(atDeployment)),
  file_health_issue: forProblem("file_health_issue", HEALTH.file_issue, { label: "File an issue", says: "Files the System health problem as an issue." }),
  send_to_self_healing: forProblem("send_to_self_healing", HEALTH.send),
  open_trackers: forNeed("open_trackers", "Open Issue trackers", "Opens Issue trackers in Configuration, where you choose each project's pick-up status.", opens(atDeployment)),
  email_invite: forNeed("email_invite", "Email invite", "Opens the invite email for this person on the Users page.", opens(atDeployment)),
  replace_model: forNeed("replace_model", REPLACE_MODEL.label, "Opens AI models, where you choose a replacement.", opens(atDeployment)),
  add_servers: asNeed("add_servers", SCALE.add_server, (given) => ({ count: need(given).add ?? 1 }), {}),
  remove_server: asNeed("remove_server", SCALE.remove_server, (given) => ({ server: need(given).server ?? "" }), { label: REMOVE_ONE }),
  raise_servers_limit: asNeed("raise_servers_limit", SCALE.raise_limit, (given) => ({ amount: need(given).limit }), {}),
  try_servers_again: asNeed("try_servers_again", SCALE.try_again, () => ({}), {}),
  open_issue: forNeed("open_issue", "Open the issue", "Opens the issue in its tracker.", opens((given) => issueUrl(need(given).ref) ?? `/goals/${goal(given)}?do=issues`)),
} satisfies Record<string, Command>;

export const NEED_COMMANDS: Command[] = Object.values(NEED);

// The command for a need's first button, and the label that button shows for this need. Null for a need with
// no action, which its page settles.
export function firstButton(asked: Needed): { command: Command; label: string } | null {
  const named = (command: Command, label = buttonLabel(command)) => ({ command, label });
  // A need about a task gets its task's button; with no task, the goal's issues.
  const ofTask = (command: Command) => named(asked.task_id ? command : NEED.show_issues);
  switch (asked.action) {
    case undefined:
    case "":
      return null;
    case "approve_plan":
      return named(NEED.approve_plan);
    case "fix_plan":
      return named(NEED.plan_again);
    case "build_plan":
      return named(NEED.build_plan);
    case "finish_goal":
      return named(NEED.finish_goal);
    // Its first button is its first later stop: Plan when an improvement would fix nothing (needOwners.ts stopsOf).
    case "improve_document":
      return named(stopsOf(asked)?.includes("improve") === false ? NEED.plan_document : NEED.improve_document);
    case "plan_document":
      return named(NEED.plan_document);
    case "improve_again":
      return named(NEED.improve_again);
    case "review_document":
      return named(NEED.review_document);
    // Its first button is the question's best answer. With no answer to pick, the button opens a field.
    case "answer_document": {
      const first = asked.question?.buttons[0];
      return named(first?.action === "choose_answer" ? NEED.answer_document : NEED.write_answer, first?.label);
    }
    case "resume":
      return named(NEED.start_now);
    case "awaited_stopped":
      return named(NEED.open_awaited);
    case "answer_plan":
      return named(NEED.answer_plan);
    // Its buttons are the question's, served with it: Add it to the goal, unless it cannot join.
    case "settle_wait": {
      const first = asked.question?.buttons[0];
      if (!first) return named(NEED.answer_plan);
      return named(first.action === "add_waited" ? NEED.add_waited : NEED.start_without, first.label);
    }
    case "accept_fix":
      return named(NEED.accept_fix);
    case "merge":
      return ofTask(NEED.merge);
    case "settle_review":
      return ofTask(NEED.merge_as_is);
    case "retry":
      return ofTask(NEED.retry);
    case "reopen_pull_request":
      return ofTask(NEED.reopen_pull_request);
    case "review":
    case "approve_change":
    case "change_sent_back":
    case "open_task":
      return ofTask(NEED.open_task);
    case "split_or_run":
    case "edit_issue":
    case "read_then_run":
    case "remove_or_run":
    case "plan_or_run":
    case "do_step":
    case "choose_repo":
    case "stuck_issue":
      return named(NEED.show_issues);
    case "choose_issues":
      return named(NEED.choose_issues);
    case "grant_github":
      return named(asked.link ? NEED.open_github_app : NEED.grant_github);
    case "no_repo_found":
      return named(NEED.choose_repos);
    case "raise_budget":
    case "raise_or_stop_watching":
      return named(NEED.raise_budget);
    // A fix task only when a check is the code's to fix (fixable), as the need's own buttons show it. With neither,
    // the checks have no page to run them from either (rerun and link come from the same pages), so the need's own
    // page settles it.
    case "fix_base":
      return asked.rerun ? named(NEED.rerun_base) : asked.fixable === false ? null : named(NEED.fix_base);
    case "raise_check_limit":
      return named(NEED.raise_check_limit);
    case "fix_setting":
    case "check_events":
    case "fix_problem":
      return named(NEED.open_logs);
    case "check_health":
      return named(NEED.open_health);
    case "file_health_issue":
      return named(NEED.file_health_issue);
    case "send_to_self_healing":
      return named(NEED.send_to_self_healing);
    case "send_invite":
      return named(NEED.email_invite);
    case "replace_model":
      return named(NEED.replace_model);
    case "servers_due":
      return asked.add ? named(NEED.add_servers, addWords(asked.add)) : named(NEED.remove_server);
    case "servers_limit":
      return asked.limit == null ? null : named(askedToRaise(NEED.raise_servers_limit, { ...asked, limit: asked.limit }), raiseWords(asked.limit));
    case "servers_failed":
      return named(NEED.try_servers_again);
    case "move_filed_issue":
    case "choose_pickup":
      return named(NEED.open_trackers);
    // An action this console does not know: the issue in its tracker, or the goal's issues.
    default:
      return named(asked.ref && issueUrl(asked.ref) ? NEED.open_issue : NEED.show_issues);
  }
}

// Whether the first button of a need about no goal and no task opens the page its row links to, so the row offers that
// page once.
export function buttonOpensItsPage({ need: asked, to }: Pick<NeedsYouItem, "need" | "to">): boolean {
  if (asked.goal_id || asked.task_id) return false;
  const runs = firstButton(asked)?.command.runs;
  return !!runs && "page" in runs && runs.page({ need: asked }) === to;
}

// An item of the needs list as a command that takes nothing more, labeled by its button and what the item is
// about: "Approve the plan: Speed up the build". Null for an item with no action.
export function needCommand(item: NeedsYouItem): Command | null {
  const first = firstButton(item.need);
  if (!first) return null;
  const given: Given = { need: item.need, amount: retryLimit(item.task, false) };
  return bind(first.command, given, { id: `${first.command.id}:${item.key}`, label: `${first.label}: ${item.title}` });
}
