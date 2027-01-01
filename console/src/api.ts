import type { Tone } from "./components/Notice";
import type { Served } from "./said";
// The console's only way to Muxxy: the /v1 REST API, through the edge (src/meta_harness/edge).
// In the cloud the edge needs a Google sign-in session (/auth); locally it names the operator itself.

import { ApiError, call, listed, query, read, send, shows } from "./client";
import type { Level } from "./access";
import { adminApi, type HealthProblem as HealthRow } from "./features/admin/api";
import { performanceApi } from "./features/performance/api";
import { trackersApi } from "./features/trackers/api";
import { stuckFollowUpsApi } from "./features/trackers/stuckFollowUps/api";
import { configApi } from "./features/config/api";
import { goalsApi } from "./features/goals/api";
import { overviewApi } from "./features/overview/api";
import { settingsApi } from "./features/settings/api";
import { githubApi } from "./features/github/api";
import { tasksApi } from "./features/tasks/api";
import { reposApi } from "./features/repos/api";
import { keysApi } from "./features/keys/api";
import { speechApi } from "./features/speech/api";
import { narrativesApi } from "./features/narratives/api";
import { celebrateApi } from "./features/celebrate/api";
import { connectApi } from "./features/connect/api";

// No page calls the service itself: it shows a described read with useData and runs a described send with
// useAction (data.test.tsx), so `call` stays here.
export { ApiError, query };
// Each feature's own types, so `import { ... } from "../api"` finds them too.
export * from "./features/admin/api";
export * from "./features/config/api";
export * from "./features/goals/api";
export type { TrackerChoices, IssueSource, Tracker, TrackerSetting, Trackers } from "./features/trackers/api";
export * from "./features/overview/api";
export * from "./features/performance/api";
export * from "./features/settings/api";
export * from "./features/github/api";
export * from "./features/tasks/api";
export * from "./features/repos/api";

// One change a person described on a goal.
export interface GoalChange {
  text: string;
  by: string;
  at: string;
  plan_version: number | null;
}

export interface Goal {
  id: string;
  // Only in the answer to creating it: what happened to each issue another goal had (moved here, or left out).
  said?: string[];
  // The specification the goal was planned from, by name and length, when it has one.
  spec?: { name: string; chars: number } | null;
  // A pull request goal's pull request, by its address (planner/pull_request_goal.py); null for any other goal.
  pull_request?: string | null;
  // The goal's short name. Null until the operator or the planner's model gives it one: goalTitle covers that.
  title: string | null;
  // The goal's description: what it is, which the planner reads.
  statement: string;
  repos: string[];
  // Why Muxxy picked each repo, by name. Null for repos a person named.
  repo_reasons?: Record<string, string> | null;
  // The label that queues an issue for the goal; null for a goal that takes only issues picked by ref.
  label: string | null;
  // The issue tracker all the goal's issues are in, fixed when it was created. Null: GitHub, as before goals named one.
  tracker?: string | null;
  // What the goal told its tracker besides its repos: for Jira, { project }. Null when the tracker asks nothing.
  tracker_settings?: Record<string, string> | null;
  modality: string;
  // Whether a planner plans the goal before its tasks run, and when an operator approved its plan.
  planned?: boolean;
  plan_approved_at?: string | null;
  status: string;
  auto_merge: boolean;
  // How much is done for the goal's tasks without asking. Absent from an older planner.
  autonomy?: "ask" | "standard" | "full" | "yolo";
  // Whether a second model reviews the goal's plans before they are approved.
  adversarial_review?: boolean;
  // Whether approving the plan makes an epic, with the plan's tasks under it.
  create_epic?: boolean | null;
  // How a goal that stopped after a stage ended (planner/goal_types.py ending): "reviewed", "accepted" or "unreviewed"
  // once its document's review is done, until its next stage's button; "improved" once a pull request fixed the
  // document and a new review found nothing that blocks, until its owner picks a later stop; "planned" once its plan is
  // approved, until Build this plan.
  // Null for any other goal, met and canceled ones too, whose status says how they ended. ending_said: the words for
  // it, as the planner says them.
  ending?: Ending | null;
  ending_said?: string;
  // The goal's type name (planner/goal_types.py give). Absent from a planner older than it.
  type?: string;
  // Its type's stages in order, the stage it is in, and the one it stops after (planner/goal_types.py give).
  stages?: Stage[];
  // Each stage's name as the goal's type says it (said.TYPE_STAGE_LABELS): read through stageLabel.
  stage_labels?: Partial<Record<string, string>>;
  // stage: as the planner works it out (goal_types.stage_and_ending).
  stage?: Stage;
  stop?: Stage;
  // The newest fix of the goal's document, as planner/document_improve.py shown serves it. Null for a goal with none.
  document_fix?: DocumentFixShown | null;
  // What the goal was created from: label names, a spec's name, an epic's key, "prompt", "picked issues" or
  // "assigned issues". Null when not known, as for a goal from before it was saved.
  source?: string[] | null;
  max_usd: string | null;
  // What the budget does when it is reached: stop the goal (block) or only warn; and how far past it a block
  // goal may go, in percent.
  budget_mode?: "block" | "warn";
  // The most one goal may spend (the task policy's max_goal_usd): the budget and its overage stop at or below it.
  budget_ceiling?: string | null;
  // The deployment's budget policy, from the task policy: under "track" no budget stops anything.
  budget_policy?: "block" | "track";
  budget_overage_percent?: number;
  // Whether the goal is getting anywhere, from where its tasks stand in the supervisor's record.
  standing?: GoalStanding | null;
  // The goals this one waits to start after (Start after), by id; empty or absent when it waits for none.
  start_after?: string[] | null;
  // Each goal it waits for, with its title and status (`unknown` when it cannot be read).
  waits_for?: { id: string; title: string; status: string }[];
  // The refs of the issues it takes when the goals it waits for end.
  start_after_pending?: string[];
  // What the page says of the tasks and issues the goal waits for, with the time of its next sweep (said.awaited).
  awaited?: { tasks: Served; issues: Served };
  // What the goal's runs had spent at the planner's last look, the spend a block goal stops at, where the goal
  // stands, and the budget a resume would set for a goal past its budget.
  spent_usd?: string;
  // What the goal has cost: its tasks' runs, the same total as its Spend section. On the goal list only; null
  // with cost_unknown saying why when it could not be read.
  cost_usd?: string | null;
  cost_unknown?: string | null;
  budget_block_at?: string | null;
  budget_state?: "ok" | "over" | "blocked";
  budget_resume_to?: string | null;
  // What the person viewing the goal may do to it now, best first (planner/goal_moves.py moves): every move its state
  // allows for whoever may change it, and none for anyone else, such as a sysadmin reading another user's goal. The
  // header draws a button for each of its moves, and every other control on the goal's page draws only when its own
  // move is listed (goals/moves.ts).
  moves?: GoalMove[];
  // Whether the person viewing the goal may change it (owners.changeable): the lists of their own goals hold only
  // these. False on another user's goal a sysadmin reads.
  mine?: boolean;
  // What the person viewing the goal may do with it (owners.give): change, approve or read (access.ts rowLevel).
  access?: Level;
  // How the goal stands against its budget now, with the alert's heading and sentence (goal_moves.budget_alert).
  budget_alert?: BudgetAlertServed;
  // Whether the goal is over (met or canceled), and whether it is being planned: which phase its page shows.
  ended?: boolean;
  planning?: boolean;
  // What the goal watches, when it watches a label (planner/watch.py); null for a goal that does not.
  watch?: GoalWatch | null;
  // What it took in. Absent on a list's row, so a row put over the page's read never replaces it.
  took_in?: TookIn | null;
  // "month" when the budget counts one calendar month at a time, as for a watching goal.
  budget_period?: "month" | null;
  // What people asked to change on the goal, oldest first (planner/goal_changes.py). plan_version is null until a
  // plan takes the change in.
  changes?: GoalChange[];
  // The most of its tasks in flight at once; null: no limit of its own.
  max_parallel?: number | null;
  priority: number;
  created_by: string;
  // The connected app they created it through, by the name it gave itself; null when they did it in Muxxy.
  created_by_app?: string | null;
  // Who owns the goal, by email, and by the name the Goals page's User column shows: their first name, else their
  // email, or Sysadmin for a goal no person owns.
  owner?: string;
  owner_name?: string;
  created_at: string;
  updated_at?: string;
  // The latest of the goal's own update and the last status change of its open tasks. Absent from an older planner.
  active_at?: string | null;
  // When the goal first became active: null for a goal saved without starting.
  started_at: string | null;
  // When the goal was met or canceled; null while it is open.
  closed_at: string | null;
  // How long the goal has run: the total as of running_as_of (null when the records cannot say), and when the
  // stretch now counting began (null when nothing counts, as while paused or closed).
  running_seconds?: number | null;
  running_since?: string | null;
  running_as_of?: string | null;
  // "sysadmin" for a goal Muxxy made to fix a problem it logged, which only a sysadmin sees. Null for a person's.
  audience?: string | null;
  // The problem a sysadmin goal fixes, as the planner keeps it: on a sysadmin goal's page only.
  health_problem?: HealthProblem | null;
}

// A problem Muxxy logged, kept by system health (planner.health_problem), with how many times it was logged in
// the last week.
export interface HealthProblem extends Pick<HealthRow, "priority" | "freshness" | "freshness_reason" | "peak_priority"> {
  signature: string;
  service: string;
  level: string;
  message: string;
  kind: string;
  state: string;
  first_seen: string;
  last_seen: string;
  week_count: number;
}

// A goal's moves (planner/goal_moves.MOVES). change: its fields, issues, plan and settings, while it is open.
// follow_up: What's left's buttons. delete: a canceled goal's delete on the Goals page.
export type GoalMove = "build" | "improve_document" | "plan_document" | "plan_build_document" | "start" | "resume" | "raise_budget" | "reopen" | "sweep" | "pause" | "cancel" | "change" | "follow_up" | "delete" | "stop" | "cancel_tasks";

// A goal's stages, in the order a goal's work goes through them (planner/goal_types.py), and their names. merge: Muxxy
// merges each pull request that passes, for a type with that stage; a goal of that type that stops after build leaves
// its pull requests for a person to merge. comment: a pull request goal's review alone, posted on the pull request.
export type Stage = "review" | "improve" | "plan" | "comment" | "build" | "merge";
export const STAGES: Stage[] = ["review", "improve", "plan", "comment", "build", "merge"];
export const STAGE_LABEL: Record<Stage, string> = { review: "Review", improve: "Improve", plan: "Plan", comment: "Comment", build: "Build", merge: "Merge" };
// A stage's name as a goal's type says it, where the type names it its own way (said.TYPE_STAGE_LABELS): a pull
// request goal's comment is its review alone, and its build is its review and its fixes. labels: the type's (GET /v1/goals/types) or the goal's
// (stage_labels), else the usual name.
export const stageLabel = (stage: Stage, labels?: Partial<Record<string, string>> | null): string => labels?.[stage] ?? STAGE_LABEL[stage] ?? stage;
// How a goal that stopped after a stage ended (planner/goal_types.py ending).
export type Ending = "reviewed" | "accepted" | "unreviewed" | "improved" | "planned";

// The fix of a goal's document (planner/document_improve.py shown): the review round it settles, where it stands
// (filing, running, landed, ended or left), its issue, its task, the repo and file its pull request changes, the
// pull request, why it ended without landing, whether the pull request adds the document as a new file, and where it
// stands in one line.
export interface DocumentFixShown {
  round: number;
  state: "filing" | "running" | "landed" | "ended" | "left";
  ref: string | null;
  task_id: string | null;
  repo: string;
  path: string;
  pr_url: string | null;
  why: string | null;
  new: boolean;
  // Where it stands, in one line (said.fix_line); empty for one that ended. Absent from an older planner.
  says?: string;
}

// How a goal stands against its budget, as the planner says it: its state, the short words after a spend figure,
// and the alert's heading and sentence. All empty but state for a goal within its budget.
export interface BudgetAlertServed {
  state: "ok" | "over" | "blocked";
  words: string;
  title: string;
  says: string;
}

// The name a goal shows in lists and headers: its title, or until it has one, the start of its description.
export function goalTitle(goal: Pick<Goal, "title" | "statement">): string {
  if (goal.title) return goal.title;
  const text = goal.statement.trim().replace(/\s+/g, " ");
  return text.length > 80 ? `${text.slice(0, 79)}…` : text;
}

// What a goal's status is shown from: a goal row, or a goal in a short list (search, a repo's goals, a goal
// started from What's left), which the planner serves with when it started, how it ended and the words for that.
export type GoalShown = Pick<Goal, "status"> & Partial<Pick<Goal, "started_at" | "ending" | "ending_said">>;

// The status a goal shows: one that stopped after a stage shows how it ended, as the planner serves it (`ending`), and
// a paused goal that never started is "not_started", told apart from one paused after running. A goal shown from no
// more than its status, as some lists hold it, shows its status.
export function goalStatus(goal: GoalShown): string {
  if (goal.ending) return goal.ending;
  return goal.status === "paused" && goal.started_at !== undefined && !goal.started_at ? "not_started" : goal.status;
}

// The statuses of a goal that has not ended (planner/store.py OPEN_GOAL_STATUSES): the Goals page's Open filter, and
// the goals a new goal may wait for.
export const OPEN_GOAL_STATUSES = ["planning", "active", "paused", "stalled", "budget_exhausted", "reviewing"];

// The words a goal's badge shows when the badge shows how the goal ended: the planner's (ending_said), such as
// "Accepted with 2 open findings", served beside every ending. The status table gives an ending only its color and
// meaning. Null for any other status, so the badge reads as the table says.
export function goalLabel(goal: GoalShown, status: string = goalStatus(goal)): string | null {
  return goal.ending && status === goal.ending && goal.ending_said ? goal.ending_said : null;
}

// A goal's label watch. repos is empty for every repo the owner can push to; stopped_at is set once it stopped.
export interface GoalWatch {
  repos: string[];
  since: string;
  stopped_at: string | null;
  // When a look first read the label; empty until one has. A goal from before it has none.
  read_at?: string | null;
}

// What a watching goal took in, which only its own page is served (planner/watch.py took_in).
export interface TookIn {
  // What it took in last: when, and which issues.
  last: { at: string; refs: string[] } | null;
  // How many issues the goal holds, counted as its board counts them.
  held?: number | null;
  // True when what it took in could not be read.
  unread?: boolean;
}

export interface IssueLink {
  ref: string;
  // A person picked it for the goal by hand; false for one the goal's label took in.
  picked?: boolean;
  // Why the planner chose the issue's repo, for an issue that named none.
  repo_reason?: string | null;
  task_id: string | null;
  state: string;
  depends_on: string[];
  refused_reason: string | null;
  // The planning run that planned the issue (planner/plans.py planned_by), on a goal's own read. Null when none is recorded.
  planning_run?: string | null;
}

// A budget hold as a request (the Task API's budget_request). For the task's own spend limit it carries the
// amount: add_usd is enough for the run, in whole dollars, and to_usd is the limit that grants it. For the
// goal's budget the goal's own resume works the amount out.
export interface BudgetRequest {
  for: "task" | "goal";
  // The run that cannot start: "fix run 2", "the review".
  what: string;
  needs_usd: string;
  left_usd?: string;
  limit_usd?: string;
  add_usd?: string;
  to_usd?: string;
  // The most one task may spend (the task policy's), and whether to_usd is past it: then no raise can be made.
  ceiling_usd?: string;
  over_ceiling?: boolean;
  // The Task Manager's raise of the task's own limit (raise_limit.for_page): raising while it is about to
  // (the hold shows no raise buttons), false with the reason once it has not within 2 minutes.
  manager?: { raising: boolean; says: string; until?: string | null };
  goal_id?: string;
  share_usd?: string;
  running?: number;
  // A hold before a task's parallel first runs: what the whole goal has left, in place of a share.
  goal_left_usd?: string;
}

// Where a task's change stands, as the server decides it (src/meta_harness/shown.py STAGES).
export type TaskStage = "queued" | "running" | "review" | "done" | "stopped";

export interface Task {
  id: string;
  external_ref: string;
  repo: string;
  task_type: string;
  // What it is for beside its type (tasks/kinds.py): "" for an ordinary task, pull_request or pull_request_review for a
  // pull request goal's.
  kind?: string;
  title: string;
  // Its short name, from the planner; null until it has one.
  name?: string | null;
  status: string;
  status_reason: string | null;
  // Served with a failed task: whether the Task Manager is about to retry it (`coming`), the line to show, when that
  // claim ends (`until`) and the reason for a retry that did not happen. The browser never works this out from the
  // task's fields.
  retry?: { coming: boolean; says: string; until: string | null; reason: string } | null;
  cancel_requested: boolean;
  goal_id: string | null;
  pr_url: string | null;
  // high: its runs route at least to the complex tier, a stronger model. Null: the tier its issue gave it.
  complexity?: string | null;
  acceptance_checks: string[];
  created_at: string;
  updated_at: string;
  // When its status last changed; with a page's own time for the row, what Last updated shows.
  status_changed_at?: string | null;
  // Seconds the task's finished runs took in all (0 for one that never ran), from its events.
  run_seconds?: number;
  // When the run going now started; null when none is going.
  running_since?: string | null;
  // Attempts the task's first run makes at once, for an operator to pick one.
  attempts?: number;
  // The task's spend limit for all its runs, when it has its own.
  max_usd?: string | null;
  // What the running task waits on: "budget" while it is held for budget, "sandbox" while its next run waits for one.
  waiting_on?: string | null;
  // The one status every page shows for it (src/meta_harness/shown.py): its review, hold and goal's pause included.
  shown?: string;
  // Where its change stands (shown.py STAGES): the Board's column and the Tasks page's tab. A task with a pull
  // request, open or merged, is in review until it ends.
  stage?: TaskStage;
  // A model works on it now: its run, a review or a fix round, in whichever stage it is.
  working?: boolean;
  // Its run ended at its pull request, so Clear takes it off the lists.
  clearable?: boolean;
  // Whether its reader may change it: whoever may change its goal. False for a sysadmin reading another user's
  // task, whose page draws none of its controls (ReadOnly). Not served by a Task API from before.
  mine?: boolean;
  // What its reader may do with it, by their level for its goal: change, approve or read (access.ts rowLevel).
  access?: Level;
  // What a task held for budget asks for, as numbers; null for any other task and for a hold with no amounts.
  budget_request?: BudgetRequest | null;
  // The operator who took the task's review over; the round waits for their verdict. Null: no one has.
  review_claimed_by?: string | null;
  // The issues a blocked task waits on, as refs.
  depends_on?: string[];
  // The issues in depends_on that are still open. Absent on a row from before the field.
  waits_on?: string[];
  // Why the scheduler holds a queued task; null for one it does not hold, and for a task in any other status.
  held?: TaskHold | null;
  // What a queued task nothing holds waits for, as the server says it; null for any other task.
  starts?: (Served & { short?: string }) | null;
  // Who has the task, from the supervisor: null for a closed task, or one it has not looked at yet.
  standing?: TaskStanding | null;
  // What a person reads for the task's last status change, at every tone and detail (said.py `served`).
  said?: Served | null;
  // Whether the task has ended (closed, failed or canceled), as the Task API decides it.
  ended?: boolean;
  // What its change to Muxxy's own repo waits for, and what its reader may press; null for any other task.
  approval?: TaskApproval | null;
}

// How a change to Muxxy's own repo stands with the people who may approve it, on its task's row
// (tasks/approval_api.py). waits: it waits for one of them now. sent_back: one of them sent it back.
// needs and why: who may approve it, and why it waits, each empty until it waits for a reader who may not approve
// it. yolo: a sysadmin's YOLO stands. presses: the buttons its reader has, in the order they show. merges: whether
// its reader may merge it at all.
export interface TaskApproval {
  waits: boolean;
  sent_back: boolean;
  needs: "" | "sysadmin" | "trusted";
  why: string;
  yolo: boolean;
  presses: string[];
  merges: boolean;
}

// A queued task's hold, from the scheduler. kind says what to do about it without reading the reason's words;
// detail names what the reason is about: goal_id, the tasks holding the places (holders), shared paths.
export interface TaskHold {
  reason: string;
  // system_parallel: every sandbox the task policy's max_parallel allows is in use (the name is older than the slots).
  kind: "goal_budget" | "goal_status" | "goal_parallel" | "system_parallel" | "goal_unread" | "repo_area" | "issue" | "kill_switch" | "draining" | "start_failed";
  since: string;
  last_checked: string;
  detail: Record<string, unknown>;
  // Whose it is to lift (scheduler/holds.py whose): a person's, with the move that lifts it (null where the
  // page's banner holds it), and whether its goal is starting again, which lifts it in a moment.
  yours?: boolean;
  move?: "raise_goal_budget" | "open_goal" | null;
  restarting?: boolean;
  // The hold as a person reads it, at every voice, and in a few words for a list's row (said.py WAITS).
  said?: (Served & { short?: string }) | null;
}

// Where a goal stands (planner/goal_standing.py): moving (a task is being worked), needs_you (nothing moves, and the
// goal's needs ask a person for something), held (paused, planning or stopped by its budget), idle or done. What it
// needs is the needs list's to say: `yours` is always empty, and goes once no console reads it.
export interface GoalStanding {
  // stopped: the goal stopped after the stage its owner set it to stop after, and goes on to the later stop they pick.
  // sysadmin_stopped: a sysadmin stopped it, for the reason they wrote, and it stays paused until its owner resumes it.
  // waits_sysadmin: nothing moves, and what is left waits for a sysadmin, such as a permission of the GitHub App.
  state: "moving" | "needs_you" | "outside" | "held" | "stopped" | "sysadmin_stopped" | "waits_sysadmin" | "watching" | "idle" | "done";
  reason: string;
  ask: string;
  yours: { task_id: string; title: string; reason: string; ask: string; since: string }[];
  moving: number;
  // The one sentence for the standing, with its reason as written in `raw` (said.standing_served).
  said?: Served;
  // The outside system the goal waits on while it is down (GET /v1/outside names it); null when none.
  outside?: string | null;
  // The stage the standing speaks for: the stage of its document the goal works, the plan of a planning goal, or the
  // stage it stopped after. The goal's page draws such a standing at its top at every stage. Null for any other, and
  // absent from an older planner.
  stage?: Stage | null;
  // The one need the standing names, by its action and its key in the needs list: the line at the top of the goal's
  // page draws its button, and no other part of the page does (needOwners.ts). Null when it names none, and absent
  // from an older planner.
  need?: { action: string; key: string } | null;
}

// Who has an open task, from the supervisor's last pass: its workflow, the scheduler, the planner's sweep,
// the supervisor itself, or an operator, who is told what to do in `ask`.
export interface TaskStanding {
  // outside: a system outside Muxxy is down and the task waits for it. system names which (GET /v1/outside).
  owner: "workflow" | "scheduler" | "planner" | "supervisor" | "operator" | "outside";
  system?: string | null;
  situation: string;
  reason: string;
  ask: string | null;
  since: string;
  checked_at: string;
  attempts: number;
  last_error: string | null;
  // The task is over: nobody has it and nothing more is done for it, whatever owner its record names.
  over?: boolean;
  // The moves a person is offered now, best first (the supervisor's moves.served): a page draws a button for
  // each it knows and decides nothing. Empty for work Muxxy or an outside system has, but what a person may
  // always do (cancel work that has not ended, take over a running review, run a canceled task again).
  moves?: string[];
  // The move marked as recommended, or null when none is: only one the supervisor ranked for a person.
  recommended?: string | null;
  // The labels of the moves only the person's own account settles (moves.LABELS): the server's, so the task's page
  // and the needs list name each button the same way.
  labels?: Record<string, string>;
  // What went wrong, said for a person (supervisor/explain.py); null when nothing did.
  diagnosis?: Diagnosis | null;
  // What the task's reviews came to, in a sentence; empty when it has had none.
  saw?: string;
  // What a person reads for the standing, at every tone and detail (said.py `served`).
  said?: Served | null;
  // The step the task is at and who owns it, as the supervisor serves them (moves.step_of). A closed task's
  // step is in the past tense, with no owner.
  step?: { name: string; owner: string } | null;
  // The Task Manager's panel within one voice budget (said.py `panel`): how it opens, then its sentence with
  // how many times Muxxy has acted. The page draws both and trims nothing.
  panel?: { opening: string; said: Served } | null;
}

// What the reader can open or do from a failure's message, where it covers more than one task. One task's own
// buttons are its standing's moves.
//   retry        send the tasks back to the queue
//   retry_more   the same, with a higher spend limit, since the last one was used up
//   task         open the task
//   config       open Configuration
//   issue        open the issue, to edit it
export type Remedy = "retry" | "retry_more" | "task" | "config" | "issue";

// What went wrong with a task or an issue, as the server says it (supervisor/explain.py).
export interface Diagnosis {
  // Failures of the same kind share it, so a list says them once.
  kind: string;
  summary: string;
  cause: string;
  fix: string;
  remedies: Remedy[];
  // The recorded error, without the wrappers around it.
  detail: string;
}

// Where a connection that stays open is opened, and the ticket that opens it. base: the edge's own address, or ""
// for the page's own. ticket: null locally, where the edge asks for none.
export interface Ticket {
  base: string;
  ticket: string | null;
}

export interface MhEvent {
  position: number;
  event_id: string;
  event_type: string;
  time_utc: string;
  source: string;
  actor: string | null;
  run_id: string | null;
  task_id: string | null;
  payload: Record<string, any>;
}

export interface Page<T> {
  items: T[];
  total: number;
}

export interface KillSwitch {
  engaged: boolean;
  // A deploy that replaces the VM drains: no new task starts, and running ones finish.
  draining?: boolean;
  changed_by: string;
  reason: string | null;
  changed_at: string;
  // How many tasks run now. Absent from an older scheduler.
  running?: number;
}

// The calls every feature shares; each feature's own calls are in features/<feature>/api.ts.
// A system outside Muxxy that is down now, from GET /v1/outside. says: one plain sentence on what that means
// here. held: how many tasks and checks wait for it, or null when those could not be read.
export interface OutsideSystem {
  id: string;
  name: string;
  since: string;
  says: string;
  url?: string;
  held: number | null;
}

export interface Outside {
  down: OutsideSystem[];
  // Those whose status page reports less than a full outage: work goes on, and only what is itself stuck waits.
  trouble: OutsideSystem[];
  checked_at: string;
}

// One thing that is true now and ends by itself, such as an outage, with what of the reader's work it affects
// (planner/conditions.py). components/NoticesFor.tsx draws it where that shows. affects: everything, or these
// tasks, goals and repos.
export interface Condition {
  key: string;
  kind: string;
  tone: Tone;
  says: string;
  since: string | null;
  url: string | null;
  label: string | null;
  // The outside system it is about, by its id. Null for a condition about none.
  system: string | null;
  affects: { everything: boolean; tasks: string[]; goals: string[]; repos: string[] };
}

const listedConditions = (found: { conditions?: Condition[] }): Condition[] =>
  Array.isArray(found?.conditions) ? found.conditions.filter((c) => typeof c?.key === "string" && !!c.affects) : [];

// Whose console a sysadmin sees (edge/app.py VIEWS): their own, or that of one of the other roles.
export type View = "sysadmin" | "user" | "muxxy_dev";

export const api = {
  // A deploy restarts the service that sends the stream, so the stream opens again and this is read with
  // everything else shown (data.ts).
  version: () => read<{ version: string; commit: string | null }>("/v1/version", { on: [] }),
  // The HTTP Gateway that runs and its ai-api-unified library, as the gateway names them. A deploy moves these too.
  gatewayVersion: () => read<{ gateway: string | null; library: string | null }>("/v1/version/gateway", { on: [] }),
  // role and areas: the person's role and their level for each area of the access table, which access.ts reads (an
  // edge from before them serves `roles` alone). view: for a sysadmin only, whose console they see: their own, a
  // regular user's or a Muxxy dev's.
  me: () => read<{ identity: string; roles?: string[]; role?: string; areas?: Record<string, Level>; view?: View }>("/v1/me", { on: ["account", "users"] }),
  // A sysadmin switches between their own console and the one a regular user or a Muxxy dev sees. The edge answers
  // every request with that role's access until they switch back.
  viewAs: (to: View) => send<{ identity: string; view: string }>("/auth/view", { method: "POST", body: JSON.stringify({ as: to }) }, { changes: [{ kinds: ["account"] }] }),
  // The newest `limit` events of these types, oldest first.
  recentEvents: (eventTypes: string[], limit: number) =>
    read<MhEvent[]>(
      "/v1/events" + query({ event_type: eventTypes.join(","), limit, before_position: Number.MAX_SAFE_INTEGER }),
      { on: ["task"] },
      (r: unknown) => listed<MhEvent>(r, "events"),
    ),
  // Read before anyone is signed in, when no stream is open.
  authConfig: () => read<{ google_client_id: string | null; version?: string; commit?: string | null; mcp_address?: string | null }>("/auth/config", { on: [] }),
  signIn: (credential: string) =>
    send<{ identity: string }>("/auth/google", { method: "POST", body: JSON.stringify({ credential }) }, { changes: [{ kinds: ["account"] }] }),
  signOut: () => send<{ signed_out: boolean }>("/auth/logout", { method: "POST" }, {}),
  // Where to open a connection that stays open, and the ticket that opens it: the stream of events, or a spoken
  // conversation with Muxxy. It changes nothing a page shows, and whoever opens the connection asks again at
  // each try, so it is no described send: only the code that opens one calls it (changes.ts, hooks.ts,
  // features/speech/talk.ts).
  ticket: (to: "stream" | "talk") => call<Ticket>(`/auth/${to}-ticket`, { method: "POST" }),
  repos: () => read<{ name: string }[]>("/v1/repos", { on: ["repo", "config"] }, (r: unknown) => listed(r, "repos")),
  // The repos a goal may name: the registry's, and every one the operator can push to with their GitHub connection.
  goalRepos: () => read<{ name: string }[]>("/v1/repos?pushable=1", { on: ["repo", "account"] }, (r: unknown) => listed(r, "repos")),
  // The last `limit` events before `before`, or the newest `limit`, for one task or several.
  events: (taskIds: string[], limit: number, before?: number) =>
    read<{ events: MhEvent[]; latest_position: number }>(
      "/v1/events" + query({ task_id: taskIds.join(","), limit, before_position: before ?? Number.MAX_SAFE_INTEGER }),
      { on: ["task"], task: taskIds.length === 1 ? taskIds[0] : undefined },
    ),
  // Every event of these types on these tasks, oldest first: a goal's attempts, for what its tasks spent. It reads
  // page after page until it has them all, so it is no one read the store can hold: data.test.tsx lists it.
  taskEvents: async (taskIds: string[], eventTypes: string[]) => {
    const found: MhEvent[] = [];
    for (let start = 0; start < taskIds.length; start += 100) {
      let from = 0;
      for (;;) {
        const page = await call<{ events: MhEvent[]; next_position: number }>(
          "/v1/events" +
            query({ task_id: taskIds.slice(start, start + 100).join(","), event_type: eventTypes.join(","), from_position: from, limit: 5000 }),
        );
        found.push(...page.events);
        if (page.events.length < 5000) break;
        from = page.next_position;
      }
    }
    return found.sort((a, b) => a.position - b.position);
  },
  search: (q: string) =>
    read<{ goals: ({ id: string; title: string } & GoalShown)[]; tasks: { id: string; title: string; status: string; shown?: string; ref: string | null }[] }>(
      "/v1/search" + query({ q }),
      { on: ["task", "goal"] },
    ),
  // The switch, and how many tasks still run, everyone's: the scheduler tells every console when that count changes
  // (sandboxes_changed). A task's own events reach only those who may read its goal.
  killSwitch: () => read<KillSwitch>("/v1/kill-switch", { on: ["config", "sandboxes"] }),
  // The outside systems that are down now, and those that have trouble; empty lists when all is well. The planner
  // tells each start and end as an event (outside.py watch), so no pace is needed.
  outside: () =>
    read<Pick<Outside, "down" | "trouble">>("/v1/outside", { on: ["outside"] }, (found: Outside) => {
      const listed = (systems: unknown) => (Array.isArray(systems) ? (systems as OutsideSystem[]).filter((d) => typeof d?.id === "string") : []);
      return { down: listed(found?.down), trouble: listed(found?.trouble) };
    }),
  // What is true now, with what of the reader's work it affects. A task that moves on is no longer affected, so it is
  // read again when a task, a goal or a repo changes, as well as when an outside system does. It fails when what is
  // affected can't be read, so the last answer stays and is read again.
  conditions: () => read<Condition[]>("/v1/conditions", { on: ["outside", "task", "goal", "issue", "repo"] }, listedConditions),
  // What is true now and affects everything. It reads none of the reader's work.
  conditionsEverywhere: () => read<Condition[]>("/v1/conditions/everywhere", { on: ["outside"] }, listedConditions),
  // Each answers the switch as it now stands, which every page shows at once.
  setKillSwitch: (engaged: boolean, reason: string) =>
    send<KillSwitch>("/v1/kill-switch", { method: "POST", body: JSON.stringify({ engaged, reason }) }, { changes: [{ kinds: ["config"] }], shows: shows(api.killSwitch(), (now: KillSwitch) => now) }),
  // stop: the kill switch on. drain: no new task starts, running ones finish. off: neither.
  setKillSwitchMode: (mode: "stop" | "drain" | "off", reason: string) =>
    send<KillSwitch>("/v1/kill-switch", { method: "POST", body: JSON.stringify({ mode, reason }) }, { changes: [{ kinds: ["config"] }], shows: shows(api.killSwitch(), (now: KillSwitch) => now) }),
  ...adminApi,
  ...performanceApi,
  ...trackersApi,
  ...stuckFollowUpsApi,
  ...configApi,
  ...goalsApi,
  ...overviewApi,
  ...settingsApi,
  ...githubApi,
  ...tasksApi,
  ...reposApi,
  ...keysApi,
  ...speechApi,
  ...narrativesApi,
  ...celebrateApi,
  ...connectApi,
};

// One server-sent-event stream for many tasks: the event service's tail, filtered by task ids.
export function tailUrl(taskIds: string[], fromPosition: number, base = "", ticket: string | null = null): string {
  return base + "/v1/events/tail" + query({ task_id: taskIds.join(","), from_position: fromPosition, ticket: ticket ?? undefined });
}

// Where an issue is and what its ref reads as, for whichever tracker the ref names (features/trackers/refs.ts).
export { issueUrl, refLabel, trackerTitle } from "./features/trackers/refs";
