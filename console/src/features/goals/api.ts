import type { Need } from "./needActions";
import { SAVES_NOTHING, listed, query, read, type Kind, type Read, send, shows } from "../../client";
import { rowsAre } from "../../data";
import { pageWith } from "../tasks/api";
import { PAGE } from "./goalsToWaitFor";
import { sourceQuery, type IssueSource } from "../trackers/api";
import { refInPath } from "../trackers/refs";
import { WRITING } from "../narratives/api";
import { OPEN_GOAL_STATUSES, type Diagnosis, type Goal, type GoalShown, type IssueLink, type MhEvent, type Page, type Stage } from "../../api";
import type { PlainLines } from "../../plainLines";
import type { Served } from "../../said";
import type { CallProvenance } from "../../toolCalls";
import type { PlannerUpdate, PlannerUpdatesRead } from "./PlannerUpdates";
import type { DescriptionsFound, FoundKey, IssueList } from "./issueFinder";
import { decimal } from "../../display";

export interface LabelCount {
  label: string;
  total: number;
  repos: Record<string, number>;
  // The label is its tracker project's, not a repo's (Jira): it is suggested whichever repos are picked.
  everywhere?: boolean;
  // How many of the label's open issues an open goal holds, and those goals.
  held: number;
  held_by: string[];
}

export interface LabelIssue {
  ref: string;
  number: number;
  title: string;
  labels: string[];
  updated_at: string;
  held_by: string | null;
}

export interface GoalDraft {
  title: string;
  statement: string;
  theme: string;
  modality: string;
  model: string;
  usd_cost: string;
  // The label drafted from, when it was one: the goal can take it. Null for a draft from several (labels):
  // a goal takes one label, so it holds the issues read (refs) as picked issues.
  label: string | null;
  labels?: string[];
  repos: string[];
  refs: string[];
}

// An issue of a goal with its task's progress, from GET /v1/goals/{id}/issues.
export interface GoalSpend {
  goal_id: string;
  max_usd: string | null;
  usd: string;
  by_kind: Record<string, string>;
  tasks: { task_id: string; title: string | null; status: string; shown?: string; usd: string; by_kind: Record<string, string>; runs: number; turns: number }[];
}

// One issue a planning task proposed. depends_on names other drafts by draft_id, or issues as owner/repo#12.
export interface PlanDraft {
  draft_id: string;
  repo: string;
  title: string;
  body: string;
  labels: string[];
  depends_on: string[];
  size?: string;
  // The most the task may spend for its size; left out for a reader who may not see the goal's spend.
  limit_usd?: string | null;
}

// A plan's decision on an issue the goal already had: run it as it is, replace it with new tasks, or leave it
// out, with the planner's reason. depends_on names what a kept issue waits on: other issues' refs, or new
// tasks' draft_id. replaced_by names the new tasks a split issue is replaced by. kind: what Muxxy does with an
// issue left out, apart from the reason's words: a step only a person can take, work already done, the same
// work as another issue, or work whose code is in a repo the goal lacks; empty for none (planner/plans.py
// OPENINGS). The planner serves it on every plan.
export type PlanDecision = "keep" | "split" | "leave_out";
export type PlanReasonKind = "person" | "already_done" | "same_work" | "other_repo" | "";
export interface PlanItem {
  ref: string;
  decision: PlanDecision;
  kind?: PlanReasonKind;
  reason: string;
  depends_on: string[];
  replaced_by: string[];
  // What the planning run worked out for a kept issue: commands that prove it done and the files it touches.
  // Approving the plan writes them to the ticket (planner/plans.py clean_item).
  checks?: string[];
  paths?: string[];
}

// An issue one of the goal's earlier plans decided on: the last decision on it, its title and the plan's version
// (planner/plan_view.py earlier).
export interface PlannedIssue extends PlanItem {
  repo: string;
  title: string;
  version: number;
}

// What a plan asks of the operator now: its state, a sentence or two, and its buttons. waiting: the planner task
// has not started, and Muxxy is at work on it. stopped: YOLO stopped on the plan, which waits for its owner.
export interface PlanAsk {
  state: "none" | "waiting" | "stopped" | "choosing" | "drafting" | "improving" | "fix_waiting" | "incomplete" | "cannot_approve" | "asks" | "ready" | "approved" | "not_approved" | "already_done";
  says: string;
  buttons: { action: "approve_plan" | "replan" | "accept_fix" | "dismiss_fix" | "raise_budget" | "fix_findings" | "review_plan"; label: string }[];
  // A second way to act beside a running review: approve the plan as it is now.
  link?: { action: "approve_plan"; label: string };
  // The step Muxxy is taking itself, in place of the buttons; says what it is doing.
  acts?: string;
  // What the page draws around the decision, decided with it (planner/actions.py plan_decision). Optional only
  // for a planner older than them.
  // Whether the plan is still being decided: the goal is planning.
  planning?: boolean;
  // Whether the review still asks something, so it is shown before the tasks.
  review_first?: boolean;
  // The review section's own button, or null when no review is offered.
  review_button?: { action: "review_plan"; label: string } | null;
  // A review of this version that did not finish: said in the decision's box with the button that runs it again.
  review_again?: { says: string; action: "review_plan"; label: string } | null;
  // While the planner drafts: what happens next at the goal's autonomy.
  note?: string;
  // A yolo goal's plan that holds nothing for its owner: Muxxy takes each step itself, so no decision is drawn.
  quiet?: boolean;
  // When the plan's first stage starts, for the line beside it.
  starts?: string;
  // A goal not yet at its Plan stage has no plan: its stages up to its stop, each with where it stands
  // (planner/plan_steps.py).
  steps?: PlanStep[];
  // What the plan asks before it is decided, each question with its buttons, and the label of the one that settles
  // every question as planned ("" when none does). Absent from a planner older than them, whose plan has its gaps.
  questions?: PlanQuestion[];
  settle_all?: string;
}

// One question a goal asks its owner, with the buttons that settle it, the recommended one first. The service decides
// them (planner/plan_questions.py, and planner/document_questions.py for a document's): a page draws them.
export interface PlanQuestion {
  key: string;
  // A gap the planner wrote, an issue in no goal that the plan's tasks wait on, or a question of the review of the
  // goal's document.
  kind: "gap" | "wait" | "document";
  says: string;
  // For a gap: its text, as every send about it names it.
  gap?: string;
  // For a wait: the issue.
  ref?: string;
  // For a document's question: its finding, which every answer to it names.
  finding?: string;
  // The issues the sentence names, each by the name it has there.
  links?: { ref: string; name: string }[];
  // settle_gap: the plan stands on this point. answer_gap: the planner plans again with `answer`. write_answer: opens a
  // field for an answer. add_waited: the issue joins the goal. start_without: the tasks start without the issue.
  // choose_answer: answers a document's question with `option`, its number among the finding's options. changes: what
  // the answer changes, in one sentence, for any button that has one to say. recommended: the review recommends this
  // answer, and why says so in one plain sentence. No answer that Muxxy wrote itself is recommended.
  buttons: { action: "settle_gap" | "answer_gap" | "write_answer" | "add_waited" | "start_without" | "choose_answer"; label: string; answer?: string; option?: number; changes?: string; recommended?: boolean; why?: string }[];
  // The label of the button that sends a written answer, with what it may spend.
  send?: string;
  note?: string;
}

export interface PlanStep {
  stage: "review" | "improve" | "plan" | "build";
  label: string;
  state: "done" | "working" | "waiting" | "next" | "not_reached";
  // The goal stops after this step.
  stop: boolean;
  task_id: string | null;
  pr_url: string | null;
}

// A change to a goal as the Change goal page holds it: the repos and label after it, the issues it adds, and
// whether it edits the description or describes a change in words (planner/goal_edits.py Change).
export interface GoalChange {
  repos: string[];
  label: string;
  refs: string[];
  // Issues the goal holds that the save takes out of it.
  drop: string[];
  described: boolean;
}

// What saving a change would do (planner/goal_edits.py what_happens). running: started tasks in a removed repo;
// ready and review_unresolved wait on an open pull request. not_started: issues in a removed repo with no work
// started; created says the goal made the issue, so only those can be closed. plan: a planning run starts on save
// (now), waits for the one drafting (waits), only keeps the change, with why (kept), or does not run (none).
// refused: each reason the save would be refused, in the save's words.
export interface ChangePreview {
  removed: string[];
  added: string[];
  running: { task_id: string; title: string | null; repo: string; status: "running" | "taken_over" | "ready" | "review_unresolved"; pr_url: string | null }[];
  not_started: { ref: string; title: string; repo: string; created: boolean }[];
  // Each issue the change takes out of the goal, with what that does to its task (planner/board.py remove_effect).
  dropped?: { ref: string; title: string; text: string; leaves_pull_request: boolean }[];
  plan: "now" | "waits" | "kept" | "none";
  why: string | null;
  planning_usd: string | null;
  refused: string[];
}

// The body of the save: only fields the request takes, never one a goal keeps from its creation.
export interface GoalSave {
  fields: Record<string, unknown>;
  refs: string[];
  drop: string[];
  text: string;
  running?: "cancel" | "finish";
  close_not_started: boolean;
}

export interface PlanGlance {
  tasks: number;
  repos: string[];
  // The most the plan's tasks may spend, each at its size's limit: an upper bound. Null until every task is sized.
  may_spend_usd: string | null;
  budget_usd: string | null;
  // Null once the goal is past planning.
  can_start: number | null;
  open_questions: number;
  unsized: number;
}

// One thing a review of a goal's plan or its document found (planner/review_run.py): its kind, what is wrong, the
// change that would settle it, what it is about (a plan's tasks, or the document's path), and its status. A document's
// finding also says whether its change is a question for the author (asks), and its first line. It opens with its plain
// lines (PlainLines), and says and change are the reviewer's evidence as written. options: the answers a question
// offers, each with what it changes and whether it keeps all the document promises; recommended names one, from 1, and
// recommended_why says why.
// answered: the answer a question was given and by whom, in the planner's words, until a fix writes it in.
export interface Finding extends PlainLines {
  id: string;
  kind: string;
  severity: "blocking" | "advice";
  says: string;
  change: string;
  tasks: string[];
  status: "open" | "fixed" | "revised" | "dismissed";
  asks?: boolean;
  options?: { answer: string; changes: string; keeps: boolean }[];
  recommended?: number;
  recommended_why?: string;
  answered?: string;
  line?: number | null;
  // A document's finding: the passage it is about, from the version reviewed, and for a file in a repo a link to that
  // line at the reviewed commit (planner/document_review.py current).
  passage?: string;
  url?: string;
}

// A review of a goal's plan or its document (planner/review_run.py current): who reviewed, how many rounds, its state,
// what it found in one line (says), every finding, their ids as a page groups them, and what they count to. A
// document's review also says where its newest review stands, where Muxxy read the text, and how many characters of
// it the review read when that was not all of it. says and groups are absent from an older planner.
export interface ReviewShown {
  model: string;
  rounds: number;
  state: "running" | "done" | "partial" | "failed" | "canceled";
  version: number | string;
  task_id: string | null;
  // False for a review that could not start: its summary says why, and what to do.
  started?: boolean;
  summary: string;
  says?: string;
  findings: Finding[];
  groups?: { blocking: string[]; advice: string[]; fixed: string[]; dismissed: string[] };
  counts: { found: number; fixed: number; open: number; advice: number; dismissed?: number };
  standing?: "" | "running" | "blocked" | "unfinished" | "passed";
  read_from?: string;
  shown_chars?: number | null;
}

// What a goal's document went through (planner/document_story.py): a sentence for each review, what it found and what
// Muxxy did about it, and the fix's pull requests it names, to link. Absent from an older planner.
export interface DocumentStory {
  says: string;
  pulls: { number: number; url: string }[];
}

// A goal type as the planner serves it (GET /v1/goals/types), with its card in New goal's step 1: the label, and
// what the card says under it.
export interface GoalTypeShown {
  name: string;
  label: string;
  says: string;
  stages: Stage[];
  may_stop_after: Stage[];
  // Each stage's name as the type says it (said.stage_labels): read through stageLabel.
  labels?: Partial<Record<string, string>>;
  // The stop a new goal of the type starts on, when it names none (goal_types.GoalType.last).
  default_stop?: Stage;
  sysadmin: boolean;
}

// An open pull request a pull request goal may take (planner/pull_request_goal.py served): offered false, with why_not,
// for one from a fork or one Muxxy opened.
export interface OpenPull {
  number: number;
  url: string;
  title: string;
  author: string;
  branch: string;
  draft: boolean;
  updated_at: string;
  offered: boolean;
  why_not: string;
}

export interface PlanVersion { version: number; source: string; created_by: string; created_by_app?: string | null; created_at: string; note: string | null; stopped_at: string | null; tasks: number; problems: number }

// A goal's plan as the planner shows it: its newest version, or none while the first is drafted.
export interface GoalPlan {
  goal_id: string;
  status: string;
  // The planning task still drafting, if one is.
  planning_task_id: string | null;
  // When planning was last asked for; absent from a planner older than this field.
  planning_asked_at?: string | null;
  // What a plan review may cost, as the planner words it, such as "4.00"; absent from a planner older than this field.
  review_usd?: string | null;
  // One planning run's limit, such as "4.00"; null when none is set.
  planning_usd?: string | null;
  approved_at: string | null;
  // Who approved the version (Muxxy for its own approval) and which version it was; null when not known.
  approved_by?: string | null;
  // The connected app they approved through; null when they did it in Muxxy.
  approved_by_app?: string | null;
  approved_version?: number | null;
  // An approval is creating the plan's tasks now (plan.created grows as each exists), and why the last one
  // stopped when it did not finish.
  approving?: boolean;
  approve_error?: string | null;
  // The label the plan's issues carry.
  label: string;
  // The plan's state and the one thing it asks now, with its buttons, the recommended one first. The service
  // decides it (planner/actions.py): a page draws it and decides nothing.
  decision?: PlanAsk;
  // What the plan waits on outside the goal that asks nobody, such as an issue another goal has, a sentence each.
  waits?: { ref: string; says: string; links: { ref: string; name: string }[] }[];
  // The plan's adversarial review; null when it has had none.
  review?: ReviewShown | null;
  // A fix the planner drafted that waits to be accepted; null when none does.
  suggestion?: { for_version: number; fixes: { gap: string; change: string }[]; changes: string[]; diff?: Record<string, { id: string; title: string }[]> } | null;
  // The plan's figures for a glance; null with no plan.
  glance?: PlanGlance | null;
  // What the plan changes about the version it is compared with: a count for each kind, and each kind's tasks.
  changes?: { from_version: number; lines: string[]; diff: Record<string, { id: string; title: string }[]> } | null;
  // A fix the planner applied itself to make this version: why (each gap with what settles it), its changes
  // as a count for each kind, and the version undo puts back. Absent or null when this version is not one.
  applied_fix?: { from_version: number; fixes: { gap: string; change: string }[]; changes: string[] } | null;
  plan: {
    version: number;
    // The new tasks the planner wrote: they exist only in the plan until it is approved.
    drafts: PlanDraft[];
    // The decision on each issue the goal already had, and those issues as they were when it was planned.
    items?: PlanItem[];
    issues?: { ref: string; repo: string; title: string }[];
    // How the plan reaches the goal, and what it does not cover.
    summary?: string;
    gaps?: string[];
    // The work the plan leaves for later, one line each: Muxxy plans it when this plan's tasks have ended.
    later?: string[];
    // The plan's points for after the release, one line each. They ask nobody anything.
    notes?: string[];
    // The answers the planner offers for a gap that is a choice, by the gap's text: the first is what the plan does now.
    gap_choices?: Record<string, string[]>;
    // Where an approval put the new tasks: the goal's tracker (true) or the meta-harness alone.
    tracked?: boolean | null;
    // Why the plan cannot be approved, as the planning model is told it; empty when it can.
    invalid: string[];
    // The same reasons in plain words for a person (planner/plans.py said): what every page shows.
    invalid_said?: string[];
    // The plan finds every part of the goal already done: no task to build, and nothing to plan again (planner/plans.py all_done).
    already_done?: boolean;
    source: "planned" | "edited" | "suggested";
    task_id: string | null;
    note: string | null;
    created: Record<string, string>;
    created_by: string;
    // The connected app they made it through; null when they did it in Muxxy.
    created_by_app?: string | null;
    created_at: string;
    // The model call that wrote this version; null when it is not known, and for a version a person edited.
    provenance?: CallProvenance | null;
  } | null;
}

// The answer to a budget resume: the goal as it now is, the old and new budgets, and how the new one was worked out.
export interface BudgetResume {
  goal: Goal;
  from: string;
  to: string;
  spent_usd: string;
  how: string;
  tasks_told: string[];
}

export interface IssueProgress {
  ref: string;
  // Set on one of the goal's own tasks, which no issue holds (GoalIssues.own_tasks): the stage it is for.
  stage?: string;
  // The issue's title, once a sweep has read it: what a card with no task yet shows.
  title?: string | null;
  repo: string;
  state: string;
  depends_on: string[];
  refused_reason: string | null;
  task_id: string | null;
  task_status: string | null;
  // When its card last changed: its task's last status change, else its issue link's last sighting (planner/board.py).
  changed_at?: string | null;
  // The one status its card, node and row show (planner/board.py shown_of); null when its card says a hold in words.
  shown?: string | null;
  task_status_reason: string | null;
  // The kind of the task's last status change: paused_with_goal while it holds for its goal's pause.
  task_reason_kind?: string | null;
  task_waiting_on?: string | null;
  // What went wrong with it, as the server says it (supervisor/explain.py): its refusal, or its task's failure.
  diagnosis?: Diagnosis | null;
  pr_url: string | null;
  pr_state: "open" | "merged" | "closed" | null;
  // inherited: the failed checks that fail on the default branch too, which are not the change's to fix.
  // stopped: the checks that stopped before they finished, which are no failure of the change. replaced: a newer
  // commit holds the checks (head), whose own record comes once they end (planner/progress.py pull_request_view).
  checks: {
    head_sha: string | null;
    state: "passed" | "failed" | "pending" | "none" | "stopped" | "replaced";
    failed: string[];
    inherited?: string[];
    stopped?: string[];
    head?: string | null;
  } | null;
  // Whose words the pull request description's opening summary is: the run's own, or a fallback the
  // meta-harness wrote from its record of the run or from the branch's files. Null when none was recorded.
  summary_source?: "run" | "recorded" | "files" | null;
  // How many fix rounds' summaries the meta-harness wrote because their runs left none usable.
  fix_summaries_written?: number;
  // What the planner's sizing found before the issue became a task; null and empty for an issue not sized.
  size?: IssueSize | null;
  size_reasons?: string[];
  // What the issue lacks: shown on its card.
  missing?: IssueGap[];
  // The model's doubts about checks or paths the issue has: shown on its card, and they hold nothing.
  doubts?: IssueDoubt[];
  // For a large issue, the smaller issues it splits into, and its own paths and checks, for the split drafts.
  split?: string[];
  paths?: string[];
  checks_named?: string[];
  // Why the issue waits for an operator instead of becoming a task, as recorded for the log: drawn only under
  // Details, through held_said.
  held_reason?: string | null;
  // For an issue that nothing moves, held or not, the buttons and the sentence are its need's (planner/stuck.py).
  // Decided by the planner (actions.held_view): what holds it, what lifts that, the buttons that does (split,
  // run_anyway, open_issue, remove_issue, replan, goal_repos; none for a hold no person's answer lifts), and the
  // hold in one served sentence with the recorded reason as its raw.
  held_kind?: string | null;
  lifted_by?: string | null;
  held_buttons?: HeldButton[];
  held_said?: Served | null;
  // Where a step only a person can take is done, as System health's setup card draws it: a console path or a page.
  held_fix?: { label: string; to?: string; href?: string } | null;
  // What its run_anyway button says, named by the planner from its hold (planner/actions.py, RUN_LABELS).
  run_label?: string | null;
  // The status it is in, the one its project needs, whether the goal's owner left it out, and whether it stays
  // where it is for that. pickup_unset: it waits because its project has no pick-up status, which a sysadmin
  // chooses, so Include cannot move it.
  tracker_status?: string | null;
  awaits_status?: string | null;
  status_choice?: "leave_out" | null;
  waits_for_status?: boolean;
  pickup_unset?: boolean;
  // Why the goal goes on without it, or ended without it (planner/aside.py).
  set_aside?: string | null;
  // The issues an operator split it into: a split issue is not split again.
  split_into?: string[];
  // Decided by the planner (splits.view): whether it was split, whether its parts run in its place so nothing
  // about it needs anyone, whether its size was why, and the reason recorded.
  was_split?: boolean;
  replaced?: boolean;
  split_for_size?: boolean;
  split_why?: string | null;
  // Decided by the planner (planner/board.py) and drawn as served: the Board's column and the card's line, whether
  // its task is at work, the outside system holding it, whether Fix with AI is offered and what it says first,
  // what removing it does, whether a set-aside issue offers its button and what it says, and where work found already done is.
  column?: BoardColumn;
  says?: string;
  // Whether its card shows says under its status, decided by the planner: only a line that adds to the status does.
  says_shown?: boolean;
  // A model works on its task now (shown.working): its run, a review or a fix round, in Running or In review.
  at_work?: boolean;
  split_in_place?: boolean;
  // Decided by the planner (planner/board.py has_card): false for a split issue whose parts run in its place, which
  // gets no card, takes no need and is in no count of the goal's issues (hasCard); and what its box opens: its task,
  // its parts' tasks, or why it has none yet.
  card?: boolean;
  opens?:
    | { kind: "task"; task_id: string }
    | { kind: "parts"; parts: { ref: string; task_id: string | null }[] }
    // said: what moves the issue next, in one served sentence, with the planning run that decides on it and the key of
    // the need that moves it (planner/issue_standing.py). why is the same sentence as plain text.
    | { kind: "waiting"; said?: Partial<Served>; why: string; run?: string | null; waits_for: string[]; need_key?: string | null };
  // For a split issue whose part needs a person: that part's ref. The part's card offers that need.
  need_ref?: string | null;
  // The key of the need its card offers, as GET /v1/needs serves it (planner/board.py): a page finds the need by
  // it and keeps no rule of its own for which need asks about which issue. Null when no need asks about it.
  need_key?: string | null;
  held_by_system?: string | null;
  fixable?: boolean;
  // Whether its box offers the X: no task yet, or a task the Task API can cancel (planner/board.py removable).
  removable?: boolean;
  remove_effect?: { text: string; leaves_pull_request: boolean };
  set_aside_retry?: boolean;
  // What its button says: Add to plan, Run again or Run as written (planner/actions.py).
  set_aside_button?: string | null;
  already_done?: string | null;
  // Decided by the planner (splits.undo_offer): whether an open split issue offers Undo split, with the confirm's
  // sentence, or why not yet (a part at work). Null when there is nothing to undo.
  undo_split?: { offered: boolean; says: string } | null;
}

// A button a held issue's card may draw: the planner lists the ones its hold allows (actions.LIFT_BUTTONS).
// open_fix: the place a step only a person can take is done in (held_fix). step_done: closes that issue as done.
// plan_again_issue: frees that issue and plans the goal again, so a plan decides on it.
// goal_repos: the goal's Repos field, for an issue held for its repo: a change there places the issue.
export type HeldButton = "split" | "run_anyway" | "open_issue" | "remove_issue" | "replan" | "open_fix" | "step_done" | "plan_again_issue" | "goal_repos";

export type BoardColumn = "queued" | "running" | "review" | "done" | "attention" | "stopped" | "canceled";

// What canceling a goal does to its tasks (GET /v1/goals/{id}/cancel-effects): task ids by what happens to them.
export interface CancelEffects {
  canceled: string[];
  stopped: string[];
  left: string[];
}

export interface LeftOut {
  plan: { name: string; title: string; why: string }[];
  bases: Need[];
}

export type IssueSize = "small" | "medium" | "large";
export type IssueGap = "acceptance_checks" | "paths" | "testable_outcome";
export interface IssueDoubt {
  part: "acceptance_checks" | "paths";
  reason: string;
}

// One part of an issue that Fix with AI drafted: the heading it goes under, whether the sizing doubted it (and
// why) or found it missing, and the text the model proposes.
export interface FixDraft {
  part: IssueGap;
  heading: string;
  doubted: boolean;
  reason: string;
  text: string;
}

// An issue's sizing as the planner records it after a fix: what its card shows.
export interface SizingRecord {
  size: IssueSize;
  reasons?: string[];
  missing?: IssueGap[];
  doubts?: IssueDoubt[];
  split?: string[];
  paths?: string[];
  checks?: string[];
}

// What fix-accept wrote: the headings added, and the issue's new sizing, or why it could not be sized again.
export interface FixAccepted {
  goal_id: string;
  ref: string;
  added: string[];
  sizing: SizingRecord | null;
  sizing_error: string | null;
}

// One issue a held issue splits into, as the operator edited it before it is created.
export interface SplitDraft {
  title: string;
  body: string;
}

// A goal's issues with what the planner knows of their states. A goal no sweep covers (met, canceled, paused,
// stalled) has its issues' states read from GitHub when this is asked for: states_checked_at says when, and
// states_complete is false when one could not be read and kept the state it had.
export interface GoalIssues {
  goal_id: string;
  goal_status?: string;
  states_checked_at?: string | null;
  states_complete?: boolean;
  issues: IssueProgress[];
  // The goal's own tasks, which no issue holds (a document's review, a planning run), placed as the issues are.
  own_tasks?: IssueProgress[];
  // The issues another goal took from this goal, newest first (planner/store.py moved_from).
  moved?: MovedIssue[];
}

// An issue another goal has now. holder: that goal's id and title; system_health and another mark a goal the reader
// may not see (a System health goal, another person's goal); null when no goal has the issue.
export interface MovedIssue {
  ref: string;
  title: string | null;
  moved_at: string;
  holder: { id: string; title?: string; system_health?: boolean; another?: boolean } | null;
}

// What a goal proposal is made from: the statement, and what is known about the goal. With goal_id, what is
// left out is read from that goal.
export interface EnrichRequest {
  statement: string;
  goal_id?: string;
  title?: string;
  repos?: string[];
  tracker?: string;
  project?: string;
  label?: string;
  issues?: { ref: string; title?: string; body?: string }[];
}

// The statement as a model rewrote it, what it added and why, and the few questions the planner cannot settle.
export interface GoalProposal {
  goal_id: string | null;
  statement: string;
  added: { what: string; why: string }[];
  questions: string[];
  model: string;
  usd_cost: string;
}

// The goals feature's calls; src/api.ts spreads them into `api`.
// One of a goal's stuck tasks, and the step the Task Manager recommends for it (planner/unstick_api.py).
export interface UnstickMove { task_id: string; name: string; step: string; does: string }
// A stuck task the action leaves for a person, or could not move, with why.
export interface UnstickLeft { task_id: string; name: string; why: string }
export interface UnstickPlan { moves: UnstickMove[]; left: UnstickLeft[] }
export interface UnstickResult { done: UnstickMove[]; failed: (UnstickMove & { why: string })[]; left: UnstickLeft[] }

// What changes a goal's row: its own record, where its tasks, issues and plan stand, and what it has spent. Its
// standing counts the issues the planner refused.
const GOAL_ROW: Kind[] = ["goal", "task", "issue", "plan", "spend"];

// A plan send answers the plan as it stands once the send is done, as its read would (planner/plan_api.py
// `shown_now`). The page shows that answer at once and does not read the plan again for it. `said` belongs to
// the send, not the plan.
const planShown = (id: string) =>
  shows(goalsApi.goalPlan(id), (answer: GoalPlan & { said?: string[] }) => {
    const plan = { ...answer };
    delete plan.said;
    return plan;
  });

// The repos and tracker an issue-picker read asks of (planner/issue_finder.py).
const pickFrom = (repos: string[], source?: IssueSource) => ({ repos: repos.join(","), ...sourceQuery(source) });

// The goal started from an item of What's left, as the read names it (planner/started_items.py): null when none
// was, or when the person reading may not see it, and then the item's why_not says one was.
export type StartedGoal = ({ id: string; title: string } & GoalShown) | null;

// One of the planner's suggestions on a goal's What's left (planner/next_steps.py): what it would do next if it
// carried the work on, with the statement of a new goal, and the goal started from it when one was. repos and
// done: the repos it touches and how someone would know it is done, which suggestions written before they were
// asked for lack.
export interface NextStep {
  id: string;
  title: string;
  why: string;
  statement: string;
  goal: StartedGoal;
  repos?: string[];
  done?: string;
}

// Whether a goal can be started from an item of What's left, and why not (planner/whats_left.py `startable`), and
// the goal started from it when one was.
interface Startable {
  can_start: boolean;
  why_not: string;
  goal: StartedGoal;
}

// An issue taken out of a goal, by a person or by its plan (planner/membership.py removed): its title as the goal
// last read it, and when it left.
export interface RemovedIssue {
  ref: string;
  title: string | null;
  repo: string | null;
  removed_at: string;
}

// An issue a merged pull request's review findings went on (planner/whats_left.py). Its title, status, closed and
// checks come from its tracker: when the tracker did not answer, they are empty, closed is null and `unread` says
// why. held_by: the open goal that has it, named "system" with no title for a System health goal.
export interface FollowUp extends Startable {
  ref: string;
  title: string;
  status: string;
  closed: boolean | null;
  pull_requests: { url: string; findings: number }[];
  repos: string[];
  checks: string[];
  held_by: { id: string; title: string } | null;
  unread: string;
}

// An issue an ended goal left open: why the goal did not finish it, served for Said, the choice that fits it where
// one does (planner/cancel_issues.py left_why), and whether Close as not planned closes it.
export interface LeftIssue extends Startable {
  ref: string;
  title: string;
  why?: Served | null;
  suggested?: "close" | null;
  // Set on an issue the goal's plan left out: the issues it waits on, open or not. Whether it can start is can_start.
  waits_on?: string[];
  can_close: boolean;
}

// A goal's What's left, as GET /v1/goals/{id}/next-steps serves it: its follow-ups, the issues it left (an ended
// goal's only) and the planner's suggestions.
export interface NextStepsRead {
  steps: NextStep[];
  written_at: string | null;
  started: ({ id: string; title: string } & GoalShown)[];
  // The goal this one was started from, when it came from that goal's What's left.
  continues: { id: string; title: string } | null;
  // The budget a goal started here is given, and what one planning run may spend (null when the planner could not
  // read the limit: every planning run has one).
  budget_usd: string;
  planning_usd: string | null;
  enabled: boolean;
  stale: boolean;
  // Why there are no suggestions, or why the ones shown are old, and what to do.
  why: string;
  // The Advanced setting `why` names, when a sysadmin's setting stopped them: a sysadmin sees a link to its field.
  fix_field?: string;
  writing: boolean;
  follow_ups: FollowUp[];
  left: LeftIssue[];
  // Why the follow-ups may be missing some, and what to do.
  unread: string;
}

// The columns `GET /v1/goals` sorts by (`sort`, with `descending`).
export type GoalSort = "title" | "user" | "status" | "cost" | "budget" | "source" | "label" | "repos" | "created";
export interface GoalOrder { sort: GoalSort; descending: boolean }
// A list of goals, or what a search found: the closest goals, the closest first, with how close each is to the search,
// from 0 to 1, by its id. It is kept beside the rows, which every list holding a goal shares.
export interface GoalsShown extends Page<Goal> { similarity?: Record<string, number> }
// The longest search the planner takes (planner/goal_search.py SEARCH_CHARS).
export const SEARCH_MOST = 200;

// Whether a goal is one these filters of the goal list keep.
const inFilters = (statuses: string[], mine: boolean) => (goal: Goal) => (!statuses.length || statuses.includes(goal.status)) && (!mine || goal.mine !== false);

export const goalsApi = {
  // A goal's row changes with its own record, where its tasks and its plan stand, and what it has spent. mine: only the
  // goals the person may change, as every list of their own goals reads them. Only the Goals page reads every goal
  // a sysadmin may see, with mine off (Only mine). For anyone else the two are the same list.
  // order: the column the server sorts every matching goal by before it cuts the page, and the direction.
  goals: (statuses: string[], offset: number, limit: number, mine = true, order?: GoalOrder): Read<Page<Goal>> =>
    read<Page<Goal>>(
      "/v1/goals" + query({ status: statuses.join(","), offset, limit, mine: mine ? "true" : undefined, sort: order?.sort, descending: order ? String(order.descending) : undefined }),
      {
        on: GOAL_ROW,
        rows: {
          kind: "goal",
          // A list the server sorts by a column other than the newest is read again when a goal changes, so the goal
          // moves to its new place.
          holds: order && !(order.sort === "created" && order.descending) ? undefined : inFilters(statuses, mine),
          of: (page) => page.items,
          put: pageWith,
        },
      },
      (r: { goals: Goal[]; total: number }) => ({ items: listed<Goal>(r, "goals"), total: r.total }),
    ),
  // The goals closest in meaning to the search, of those the same filters would list (planner/goal_search.py). system:
  // only the goals System health started, or none of them, so the closest are picked from the goals the page shows. Each
  // search is a paid model call, so it is read `once`: a goal that changes is read alone.
  searchGoals: (q: string, statuses: string[], mine: boolean, system: boolean): Read<GoalsShown> =>
    read<GoalsShown>(
      "/v1/goals" + query({ q, status: statuses.join(","), mine: mine ? "true" : undefined, system_health: String(system) }),
      {
        on: GOAL_ROW,
        once: true,
        rows: {
          kind: "goal",
          holds: inFilters(statuses, mine),
          of: (page) => page.items,
          put: (page, items) => ({ ...page, ...pageWith(page, items) }),
        },
      },
      (r: { goals: (Goal & { similarity: number })[]; total: number }) => {
        const found = listed<Goal & { similarity: number }>(r, "goals");
        return {
          items: found.map(({ similarity: _similarity, ...goal }) => goal as Goal),
          total: r.total,
          similarity: Object.fromEntries(found.map((goal) => [goal.id, goal.similarity])),
        };
      },
    ),
  // The goals that have not ended: one read for every part that shows them, each picking its own. page: which
  // page of the most one read serves. A part that must see every open goal reads them all (openGoals.ts).
  openGoals: (page = 0): Read<Page<Goal>> => goalsApi.goals(OPEN_GOAL_STATUSES, page * PAGE, PAGE),
  // A goal's row is read again on a change to the goal or its work. Most health events name no goal, so a read
  // that listened to those would run again for every goal in view on each of them. The card of the problem a goal
  // fixes (HealthProblem) is as new as the row: it moves with the goal's own changes, and when the page or the
  // stream of changes opens.
  goal: (id: string) => read<Goal & { issues: IssueLink[] }>(`/v1/goals/${id}`, { on: GOAL_ROW, goal: id, row: "goal" }),
  // The newest goals met, as their events, oldest first: the Inbox tells the person of each new one, so it is
  // read in view or not.
  goalsMet: () =>
    read<MhEvent[]>(
      "/v1/events" + query({ event_type: "goal_met", limit: 100, before_position: Number.MAX_SAFE_INTEGER }),
      { on: ["goal"], always: true },
      (r: unknown) => listed<MhEvent>(r, "events"),
    ),
  // The system's parallel limit, which a goal inherits and may lower.
  // The most one goal may spend (the task policy's max_goal_usd), read with no goal so New goal can hold a budget to it.
  budgetCeiling: () => read<{ ceiling_usd: string }>("/v1/goals/budget-ceiling", { on: ["config"] }),
  // Every goal type, as New goal offers them (planner/goal_types.py served): its card, which step 1 draws, its stages
  // in order and the stages it may stop after, which Stop after offers.
  goalTypes: () => read<{ types: GoalTypeShown[] }>("/v1/goals/types", { on: [] }),
  limits: () => read<{ max_parallel: number | null; max_sandboxes: number | null; track_new_tasks?: boolean }>("/v1/limits", { on: ["config"] }),
  createGoal: (body: Record<string, unknown>) => send<Goal>("/v1/goals", { method: "POST", body: JSON.stringify(body) }, { changes: [{ kinds: ["goal", "needs"] }] }),
  // Goals from labels: every label on the registered repos' open issues, a label's issues, and a drafted goal.
  // source, here and below: which tracker's issues, and what it asks of a goal; the default tracker's when left out.
  labels: (repo?: string, source?: IssueSource) =>
    read<{ repos: string[]; labels: LabelCount[] }>("/v1/labels" + query({ repo, ...sourceQuery(source) }), { on: ["issue", "repo"] }),
  // Remove an issue from its goal. force: also when its task has a pull request open, which is left open.
  removeIssue: (goalId: string, ref: string, force = false) =>
    send<{ dropped: string; task_canceled: string | null }>(`/v1/goals/${goalId}/issues/${refInPath(ref)}${force ? "?force=true" : ""}`, { method: "DELETE" }, { changes: [{ kinds: ["issue", "task", "goal", "plan", "needs"], goal: goalId }] }),
  // Frees an issue left for a person, or one that nothing moves, and plans its goal again (planner/plan_issue_again.py):
  // the goal goes back to planning, or a watching goal's intake runs again. said: why no planning run started.
  planIssueAgain: (goalId: string, ref: string) =>
    send<{ ref: string; lifted: boolean; said?: string[] }>(`/v1/goals/${goalId}/issues/${refInPath(ref)}/plan-again`, { method: "POST" }, { changes: [{ kinds: ["goal", "plan", "issue", "needs"], goal: goalId }] }),
  // Close an issue the goal removed, as won't do, the way its tracker closes one (planner/close_removed.py).
  closeRemovedIssue: (goalId: string, ref: string) =>
    send<{ ref: string; closed: boolean }>(`/v1/goals/${goalId}/issues/${refInPath(ref)}/close`, { method: "POST" }, { changes: [{ kinds: ["issue"], goal: goalId }] }),
  // Deletes the canceled goals picked, and brings them back for Undo (planner/goal_cleanup.py). left: the reason for each id kept.
  deleteCanceledGoals: (goalIds: string[]) =>
    send<{ deleted: string[]; left: Record<string, string> }>("/v1/goals", { method: "DELETE", body: JSON.stringify({ goal_ids: goalIds }) }, { changes: [{ kinds: ["goal"] }] }),
  restoreGoals: (goalIds: string[]) =>
    send<{ restored: string[] }>("/v1/goals/restore", { method: "POST", body: JSON.stringify({ goal_ids: goalIds }) }, { changes: [{ kinds: ["goal"] }] }),
  addIssues: (goalId: string, refs: string[]) =>
    // said: what happened to each issue another goal had (moved here, or left out).
    send<{ added: string[]; said?: string[] }>(`/v1/goals/${goalId}/issues`, { method: "POST", body: JSON.stringify({ refs }) }, { changes: [{ kinds: ["issue", "plan", "goal", "needs"], goal: goalId }] }),
  // Save a described change on the goal; the answer is the goal's row, as its own read serves it. said: why no
  // planning run started, when its start was refused: the change stays saved.
  changeGoal: (goalId: string, text: string) =>
    send<Goal & { issues: IssueLink[]; said?: string[] }>(`/v1/goals/${goalId}/changes`, { method: "POST", body: JSON.stringify({ text }) }, { row: { kind: "goal", id: goalId }, changes: [{ kinds: ["goal", "issue", "plan", "needs"], goal: goalId }] }),
  // The repos Muxxy would pick for a description, each with its reason. Saves nothing on the goal, so it names no
  // goal row; the pick is a paid model call, so it changes the goal's spend.
  pickRepos: (goalId: string, statement: string) =>
    send<{ repos: Record<string, string>; said?: string }>(`/v1/goals/${goalId}/repos/pick`, { method: "POST", body: JSON.stringify({ statement }), headers: SAVES_NOTHING }, { changes: [{ kinds: ["spend"], goal: goalId }] }),
  // What saving the change would do, with the change in the query. It is out of date when the goal, its tasks,
  // its issues or its plan change.
  goalChange: (goalId: string, change: GoalChange) =>
    read<ChangePreview>(
      `/v1/goals/${goalId}/change` + query({ repos: change.repos.join(","), label: change.label, refs: change.refs.join(","), drop: change.drop.length ? change.drop.join(",") : undefined, described: change.described ? "true" : undefined }),
      { on: ["goal", "task", "issue", "plan"], goal: goalId },
    ),
  // Save the whole change in one request (planner/goal_save.py): the settings that changed, the issues to add, the
  // described change and the choices the preview asked for. The answer is the goal's row with `said` (why no
  // planning run started) and `done.errors` (each step another system refused).
  saveGoalChange: (goalId: string, change: GoalSave) =>
    send<Goal & { issues: IssueLink[]; said?: string[]; done?: { errors?: string[] } }>(
      `/v1/goals/${goalId}/change`,
      { method: "POST", body: JSON.stringify(change) },
      { row: { kind: "goal", id: goalId }, changes: [{ kinds: ["goal", "issue", "task", "plan", "needs"], goal: goalId }] },
    ),
  labelIssues: (repo: string, label: string, source?: IssueSource) =>
    read<LabelIssue[]>(`/v1/repos/${repo}/issues` + query({ label, ...sourceQuery(source) }), { on: ["issue"] }, (r: unknown) => listed(r, "issues")),
  // The issue picker's reads: a tracker's open issues to pick from, the ones whose description has the typed words,
  // and issues by key, each with why it cannot be picked. An issue that joins or leaves a goal changes which goal
  // holds it.
  openIssues: (repos: string[], source?: IssueSource) => read<IssueList>("/v1/trackers/issues/list" + query(pickFrom(repos, source)), { on: ["issue"] }),
  issueSearch: (text: string, repos: string[], source?: IssueSource) =>
    read<DescriptionsFound>("/v1/trackers/issues/search" + query({ q: text.slice(0, 200), ...pickFrom(repos, source) }), { on: ["issue"] }),
  issuesByKey: (keys: string[], repos: string[], source?: IssueSource) =>
    read<{ found: FoundKey[] }>("/v1/trackers/issues/find" + query({ keys: keys.join(","), ...pickFrom(repos, source) }), { on: ["issue"] }),
  // The title a goal with this description would get, saved nowhere: the New goal page shows it as its title.
  goalTitle: (statement: string) => send<{ title: string }>("/v1/goals/title", { method: "POST", body: JSON.stringify({ statement }), headers: SAVES_NOTHING }, {}),
  // The GitHub permission the goal's issues need before it starts, from their Paths: Need objects, none when it is there.
  newGoalNeeds: (body: { labels: string[]; repos: string[]; refs: string[]; tracker?: string; tracker_settings?: Record<string, string> }) =>
    send("/v1/goals/scope-need", { method: "POST", body: JSON.stringify(body), headers: SAVES_NOTHING }, {}, (r: { needs: Need[] }) => r.needs),
  draftGoal: (body: { labels: string[]; repos: string[]; refs: string[]; tracker?: string; tracker_settings?: Record<string, string> }) =>
    send<GoalDraft>("/v1/goals/draft", { method: "POST", body: JSON.stringify(body), headers: SAVES_NOTHING }, {}),
  // A title and description for the goal a specification asks for, saved nowhere: the form fills them in.
  draftFromSpec: (body: {
    spec: { name: string; text: string } | { ref: string };
    repos: string[];
    tracker?: string;
    tracker_settings?: Record<string, string>;
  }) => send<{ title: string; statement: string; spec: string }>("/v1/goals/draft-from-spec", {
    method: "POST",
    body: JSON.stringify(body),
    headers: SAVES_NOTHING,
  }, {}),
  // Cancel a goal. closeIssues: also close, as not planned, the open issues its plans created in its tracker.
  // `issues` comes back then: the refs closed, and each that could not be closed with why.
  cancelGoal: (id: string, closeIssues: boolean) =>
    send<{ issues?: { closed: string[]; errors: string[] } }>(`/v1/goals/${id}/cancel`, {
      method: "POST",
      body: JSON.stringify({ close_issues: closeIssues }),
    }, { changes: [{ kinds: ["goal", "plan", "task", "issue", "needs"], goal: id }] }),
  // What canceling the goal would do to its tasks, by the rule the cancel applies.
  cancelEffects: (id: string) => read<CancelEffects>(`/v1/goals/${id}/cancel-effects`, { on: ["task", "goal"], goal: id }),
  // Close, as not planned, the open issues an ended goal created (each of its What's left issues with can_close).
  // What's left drops each one closed at once, as its next read would: an ended goal's read writes, so its path is
  // the one with no ?write=false.
  closeLeftOpen: (id: string) =>
    send<{ closed: string[]; errors: string[] }>(`/v1/goals/${id}/close-left-open`, { method: "POST" }, {
      changes: [{ kinds: ["issue"], goal: id }],
      shows: shows(goalsApi.nextSteps(id, true), (answer: { closed: string[] }, shown) => shown && { ...shown, left: (shown.left ?? []).filter((issue) => !answer.closed.includes(issue.ref)) }),
    }),
  goalAction: (id: string, action: "pause" | "resume" | "cancel" | "complete" | "reopen" | "sweep") =>
    send<unknown>(`/v1/goals/${id}/${action}`, { method: "POST" }, { changes: [{ kinds: ["goal", "task", "plan", "needs"], goal: id }] }),
  // A sysadmin's Stop of another user's goal, for the reason they write (planner/goal_moves.py stop): it pauses as
  // the owner's pause does.
  stopGoal: (id: string, reason: string) =>
    send<unknown>(`/v1/goals/${id}/stop`, { method: "POST", body: JSON.stringify({ reason }) }, { changes: [{ kinds: ["goal", "task", "plan", "needs"], goal: id }] }),
  // A sysadmin's cancel of every task of another person's goal on Muxxy's own repo, for the reason they write
  // (planner/cancel_tasks_api.py): the goal stops as at stopGoal.
  cancelGoalTasks: (id: string, reason: string) =>
    send<unknown>(`/v1/goals/${id}/cancel-tasks`, { method: "POST", body: JSON.stringify({ reason }) }, { changes: [{ kinds: ["goal", "task", "plan", "needs"], goal: id }] }),
  // A goal that stopped after a stage goes on to the later stop its owner picked (planner/goal_types.py later_stops):
  // Improve, Plan, or Plan and build, which is the stop after build.
  nextStage: (id: string, stop: Stage) =>
    send<unknown>(`/v1/goals/${id}/resume`, { method: "POST", body: JSON.stringify({ stop }) }, { changes: [{ kinds: ["goal", "task", "plan", "needs"], goal: id }] }),
  // A proposed statement for a goal, saved nowhere; and saving the one the operator accepted on a goal.
  enrichGoal: (body: EnrichRequest) => send<GoalProposal>("/v1/goals/enrich", { method: "POST", body: JSON.stringify(body), headers: SAVES_NOTHING }, {}),
  // These answer the goal's row, as its own read serves it: every list that holds the goal shows it at once.
  acceptEnrichment: (id: string, statement: string) =>
    send<Goal>(`/v1/goals/${id}/enrich/accept`, { method: "POST", body: JSON.stringify({ statement }) }, { row: { kind: "goal", id }, changes: [{ kinds: ["goal", "plan", "needs"], goal: id }] }),
  // A change of its repos also places the issues held for their repo and plans the goal again (issue_repo.py).
  patchGoal: (id: string, fields: Record<string, unknown>) =>
    send<Goal>(`/v1/goals/${id}`, { method: "PATCH", body: JSON.stringify(fields) }, { row: { kind: "goal", id }, changes: [{ kinds: ["goal", "issue", "plan", "needs"], goal: id }] }),
  // Raise the budget of a goal over it or stopped by it: by addUsd, or by an amount the planner works out.
  resumeBudget: (id: string, toUsd?: number) =>
    send<BudgetResume>(`/v1/goals/${id}/resume-budget`, {
      method: "POST",
      body: JSON.stringify(toUsd === undefined ? {} : { to_usd: decimal(toUsd, 2) }),
    }, { changes: [{ kinds: ["goal", "task", "spend", "needs"], goal: id }] }),
  // The review of the goal's document; null before its first. Review again reads the document where it lives and
  // reviews it; Accept as it is leaves the open findings open and moves the goal on, and answers the goal's row. Its
  // story reads the fix's task and the needs list, so a change to either reads it again.
  documentReview: (id: string) => read<{ review: ReviewShown | null; story?: DocumentStory | null }>(`/v1/goals/${id}/document-review`, { on: ["goal", "task", "needs"], goal: id }),
  reviewDocument: (id: string) =>
    send<{ review: ReviewShown | null }>(`/v1/goals/${id}/document-review`, { method: "POST" }, {
      shows: shows(goalsApi.documentReview(id), (answer: { review: ReviewShown | null }) => answer),
      changes: [{ kinds: ["goal", "needs"], goal: id }],
    }),
  // The answer to a question the document's review asks, by the finding it is about: one of its options, by its number,
  // or the owner's own words. It answers the review as its read does, and the document's fix starts after it.
  answerDocument: (id: string, finding: string, answer: { option: number } | { words: string }) =>
    send<{ review: ReviewShown | null; story?: DocumentStory | null }>(`/v1/goals/${id}/document-review/answers`, { method: "POST", body: JSON.stringify({ finding, ...answer }) }, {
      shows: shows(goalsApi.documentReview(id), (answered: { review: ReviewShown | null; story?: DocumentStory | null }) => answered),
      changes: [{ kinds: ["goal", "needs"], goal: id }],
    }),
  acceptDocument: (id: string) =>
    send<Goal>(`/v1/goals/${id}/document-review/accept`, { method: "POST" }, { row: { kind: "goal", id }, changes: [{ kinds: ["goal", "task", "plan", "needs"], goal: id }] }),
  // Fix the document in a pull request as its review asks (Improve the document), or run a fix that ended without
  // landing again (Improve again). Answers the goal's row; the fix files an issue and starts its task.
  improveDocument: (id: string) =>
    send<Goal>(`/v1/goals/${id}/document-improve`, { method: "POST" }, { row: { kind: "goal", id }, changes: [{ kinds: ["goal", "task", "issue", "needs"], goal: id }] }),
  // Where the goal's money went: each task's spend, and the goal's by kind of run.
  goalSpend: (id: string) => read<GoalSpend>(`/v1/goals/${id}/spend`, { on: ["spend", "task", "goal"], goal: id }),
  // The planner's updates on the goal, newest first; and one written now.
  goalUpdates: (id: string) => read<PlannerUpdatesRead>(`/v1/goals/${id}/updates`, { on: ["goal"], goal: id }),
  askForGoalUpdate: (id: string) => send<{ update: PlannerUpdate | null }>(`/v1/goals/${id}/updates`, { method: "POST" }, { changes: [{ kinds: ["goal"], goal: id }] }),
  // A feature goal's plan: read it, save edited drafts as its next version, ask for a new one, approve it.
  // pace: how often a part reads it again while the planner drafts or an approval creates its tasks, which no
  // event follows step by step; always: also while the tab is out of view.
  goalPlan: (id: string, pace?: { ms: number; why: string; always?: boolean }) =>
    read<GoalPlan>(`/v1/goals/${id}/plan`, { on: ["plan", "goal", "issue"], goal: id, ...(pace ? { every: { ms: pace.ms, why: pace.why }, always: pace.always } : {}) }),
  // One saved version of the plan, each task with the words and size it was saved with.
  // A saved version of a plan never changes.
  goalPlanVersion: (id: string, version: number) =>
    read<{ goal_id: string; plan: { version: number; drafts: (PlanDraft & { size?: string })[] } }>(`/v1/goals/${id}/plan/versions/${version}`, { on: [] }),
  // The plan's adversarial review: ask for one, send the planner back for what is open, dismiss a finding, and
  // turn the goal's reviews on or off. Each answers the plan as it now is, but the setting, which answers the goal.
  reviewPlan: (id: string) => send<GoalPlan>(`/v1/goals/${id}/plan/review`, { method: "POST" }, { shows: planShown(id), changes: [{ kinds: ["plan", "goal", "needs"], goal: id }] }),
  fixFindings: (id: string) => send<GoalPlan>(`/v1/goals/${id}/plan/review/fix`, { method: "POST" }, { shows: planShown(id), changes: [{ kinds: ["plan", "goal", "needs"], goal: id }] }),
  // Say one of the newest version's open questions is not a problem.
  dismissPlanGap: (id: string, version: number, gap: string) =>
    send<GoalPlan>(`/v1/goals/${id}/plan/gaps/dismiss`, { method: "POST", body: JSON.stringify({ version, gap }) }, { shows: planShown(id), changes: [{ kinds: ["plan", "goal", "needs"], goal: id }] }),
  // An issue in no goal that the plan's tasks wait on: add it to the goal, which takes it in at once, or start the
  // tasks without it. said: what could not be done to the issue, such as its move to the project's pick-up status.
  addWaited: (id: string, ref: string) =>
    send<GoalPlan & { said?: string[] }>(`/v1/goals/${id}/plan/waits/add`, { method: "POST", body: JSON.stringify({ ref }) }, { shows: planShown(id), changes: [{ kinds: ["plan", "goal", "issue", "needs"], goal: id }] }),
  startWithout: (id: string, ref: string) =>
    send<GoalPlan & { said?: string[] }>(`/v1/goals/${id}/plan/waits/without`, { method: "POST", body: JSON.stringify({ ref }) }, { shows: planShown(id), changes: [{ kinds: ["plan", "goal", "needs"], goal: id }] }),
  dismissPlanFinding: (id: string, finding: string) => send<GoalPlan>(`/v1/goals/${id}/plan/review/findings/${encodeURIComponent(finding)}/dismiss`, { method: "POST" }, { shows: planShown(id), changes: [{ kinds: ["plan", "goal", "needs"], goal: id }] }),
  setPlanReview: (id: string, on: boolean) => send<Goal>(`/v1/goals/${id}/plan/review-setting`, { method: "PUT", body: JSON.stringify({ on }) }, { row: { kind: "goal", id }, changes: [{ kinds: ["goal", "plan"], goal: id }] }),
  // The issues the goal's plans before its newest one decided on, newest first, each with the last decision on it. The
  // list changes when a plan is approved, or when an issue leaves the goal or is planned again.
  goalPlannedEarlier: (id: string) => read<{ issues: PlannedIssue[] }>(`/v1/goals/${id}/plan/earlier`, { on: ["plan", "issue"], goal: id }),
  planVersions: (id: string) => read<{ versions: PlanVersion[] }>(`/v1/goals/${id}/plan/versions`, { on: ["plan"], goal: id }),
  // The specification a goal was planned from: its name and text.
  // A repo's Markdown and text files, the likeliest specifications first. complete: false when there are more.
  // A repo's open pull requests, for a pull request goal's pick: nothing a change elsewhere says, so it is read once.
  repoPulls: (repo: string) => read<{ repo: string; pulls: OpenPull[] }>(`/v1/repos/${repo}/pulls`, { on: [] }),
  specFiles: (repo: string) => read<{ files: { path: string }[]; complete: boolean }>(`/v1/repos/${repo}/spec-files`, { on: [] }),
  // One of them, read as a specification's name and text.
  specFileText: (repo: string, path: string) =>
    read<{ path: string; name: string; text: string }>(`/v1/repos/${repo}/spec-files/text?path=${encodeURIComponent(path)}`, { on: [] }),
  goalSpec: (id: string) => read<{ name: string; text: string }>(`/v1/goals/${id}/spec`, { on: [] }),
  // What getting the goal's stuck tasks moving would do, and doing it: each takes its recommended step.
  unstickPlan: (id: string) => read<UnstickPlan>(`/v1/goals/${id}/unstick`, { on: ["task", "goal"], goal: id }),
  // Stops a watching goal's watch (on: false), or starts it again while the goal is open (on: true).
  setWatch: (id: string, on: boolean) =>
    send<Goal>(`/v1/goals/${id}/watch`, { method: "POST", body: JSON.stringify({ on }) }, { row: { kind: "goal", id }, changes: [{ kinds: ["goal", "needs"], goal: id }] }),
  unstick: (id: string) => send<UnstickResult>(`/v1/goals/${id}/unstick`, { method: "POST" }, { changes: [{ kinds: ["task", "goal", "plan", "needs"], goal: id }] }),
  // items: the decisions on the goal's issues; left out, those of the version before stay.
  savePlan: (id: string, drafts: PlanDraft[], items?: PlanItem[]) =>
    send<GoalPlan>(`/v1/goals/${id}/plan`, { method: "PUT", body: JSON.stringify(items ? { drafts, items } : { drafts }) }, { shows: planShown(id), changes: [{ kinds: ["plan", "goal", "needs"], goal: id }] }),
  // The planner's suggested fix for the plan: make it the plan's next version, or leave it behind.
  // Start the task that fixes a base branch this goal's tasks found failing its checks.
  fixBase: (id: string) => send<{ goal_id: string; started: string[] }>(`/v1/goals/${id}/base-fix`, { method: "POST" }, { changes: [{ kinds: ["task", "goal", "needs"], goal: id }] }),
  // Start the task that raises a check's time limit that is too low in one of this goal's repos.
  raiseCheckLimit: (id: string) => send<{ goal_id: string; started: string[] }>(`/v1/goals/${id}/check-limit`, { method: "POST" }, { changes: [{ kinds: ["task", "goal", "needs"], goal: id }] }),
  // Run the code host's failed checks on that base again.
  rerunBase: (id: string) => send<{ goal_id: string; rerun: Record<string, string[]> }>(`/v1/goals/${id}/base-rerun`, { method: "POST" }, { changes: [{ kinds: ["task", "goal", "needs"], goal: id }] }),
  acceptFix: (id: string) => send<GoalPlan>(`/v1/goals/${id}/suggestion/accept`, { method: "POST" }, { shows: planShown(id), changes: [{ kinds: ["plan", "goal", "needs"], goal: id }] }),
  dismissFix: (id: string) => send<GoalPlan>(`/v1/goals/${id}/suggestion/dismiss`, { method: "POST" }, { shows: planShown(id), changes: [{ kinds: ["plan", "goal", "needs"], goal: id }] }),
  // Put back the plan the planner's applied fix replaced.
  undoFix: (id: string) => send<GoalPlan>(`/v1/goals/${id}/plan/undo-fix`, { method: "POST" }, { shows: planShown(id), changes: [{ kinds: ["plan", "goal", "needs"], goal: id }] }),
  // said: why no planning run started, when its start was refused after the note was saved as a change.
  replan: (id: string, note: string) =>
    send<GoalPlan & { said?: string[] }>(`/v1/goals/${id}/replan`, { method: "POST", body: JSON.stringify({ note }) }, { shows: planShown(id), changes: [{ kinds: ["plan", "goal", "needs"], goal: id }] }),
  // track: whether the plan's new tasks become issues in the goal's tracker, or are kept in the meta-harness.
  approvePlan: (id: string, track = true) => send<GoalPlan>(`/v1/goals/${id}/approve`, { method: "POST", body: JSON.stringify({ track }) }, { shows: planShown(id), changes: [{ kinds: ["plan", "goal", "task", "issue", "needs"], goal: id }] }),
  // A held issue: make it a task whatever its size and gaps, or create the smaller issues it splits into.
  // planned: false when the goal has no issue left to plan over, so it went back to not started.
  // Including an issue moves it to its pick-up status first: not_moved names each one that did not move, and why.
  chooseStatuses: (id: string, include: string[], leave_out: string[]) =>
    send<{ planned: boolean; not_moved: { ref: string; reason: string }[] }>(`/v1/goals/${id}/issues/statuses`, { method: "POST", body: JSON.stringify({ include, leave_out }) }, { changes: [{ kinds: ["issue", "plan", "goal", "needs"], goal: id }] }),
  // What the goal goes on without beside its issues: parts of its plan, and default branches not repaired.
  leftOut: (id: string) => read<LeftOut>(`/v1/goals/${id}/left-out`, { on: ["issue", "plan", "goal"], goal: id }),
  // The issues taken out of the goal, newest first, each offered back with Add back (planner/membership.py).
  removedIssues: (id: string) =>
    read<RemovedIssue[]>(`/v1/goals/${id}/removed`, { on: ["issue", "goal"], goal: id }, (r: unknown) => listed<RemovedIssue>(r, "issues")),
  // Work again on an issue the goal set aside. A met goal is reopened.
  retrySetAside: (id: string, ref: string) =>
    send<{ did: string; reopened: boolean }>(`/v1/goals/${id}/set-aside/retry`, { method: "POST", body: JSON.stringify({ ref }) }, { changes: [{ kinds: ["issue", "plan", "goal", "task", "needs"], goal: id }] }),
  // A split issue takes back its parts that are not done and runs as one (planner/undo_split.py). errors: the
  // parts the tracker would not close, each with what to do.
  undoSplit: (id: string, ref: string) =>
    send<{ ref: string; taken_back: string[]; done: string[]; errors: string[] }>(`/v1/goals/${id}/issues/undo-split`, {
      method: "POST",
      body: JSON.stringify({ ref }),
    }, { changes: [{ kinds: ["issue", "plan", "goal", "task", "needs"], goal: id }] }),
  runAnyway: (id: string, ref: string) =>
    send<{ goal_id: string; ref: string; run_anyway: boolean }>(`/v1/goals/${id}/issues/run-anyway`, {
      method: "POST",
      body: JSON.stringify({ ref }),
    }, { changes: [{ kinds: ["issue", "plan", "goal", "task", "needs"], goal: id }] }),
  // The parts of a held issue as the planner drafts them: each a complete issue, to edit before splitting.
  splitDrafts: (id: string, ref: string) =>
    send<{ ref: string; drafts: SplitDraft[] }>(`/v1/goals/${id}/issues/split-drafts`, { method: "POST", body: JSON.stringify({ ref }) }, {}),
  splitIssue: (id: string, ref: string, issues: SplitDraft[]) =>
    send<{ goal_id: string; ref: string; created: string[] }>(`/v1/goals/${id}/issues/split`, {
      method: "POST",
      body: JSON.stringify({ ref, issues }),
    }, { changes: [{ kinds: ["issue", "plan", "goal", "task", "needs"], goal: id }] }),
  // Fix with AI: a draft of each part an issue's sizing marks, written nowhere; and the operator's edited parts,
  // written to the issue, which is then sized again.
  // kept: the draft is one an accept kept while the issue's task ran; fresh asks the model past it.
  fixDraft: (id: string, ref: string, fresh = false) =>
    send<{ ref: string; kept?: boolean; drafts: FixDraft[] }>(`/v1/goals/${id}/issues/fix-draft`, {
      method: "POST",
      body: JSON.stringify(fresh ? { ref, fresh } : { ref }),
    }, {}),
  fixAccept: (id: string, ref: string, parts: { part: IssueGap; text: string }[]) =>
    send<FixAccepted>(`/v1/goals/${id}/issues/fix-accept`, { method: "POST", body: JSON.stringify({ ref, parts }) }, { changes: [{ kinds: ["issue", "plan", "goal", "task", "needs"], goal: id }] }),
  // Each of a goal's issues with its task's status and its pull request's state and checks, with the goal's
  // status and when its issues' states were read from GitHub.
  // A goal's What's left: its follow-ups and the issues it left, read from Muxxy's records on every read, and the
  // planner's suggestions. write: the planner writes the suggestions now if it has not (an ended goal, or one the
  // operator asked for); a running goal's page shows what is stored. A writing ends with next_steps_written, and a
  // follow-up filed or added to with follow_ups_filed or follow_ups_added: each a change of the goal. A writing
  // that fails sends no event. paced: suggestions are being written (beingWritten, narratives/api.ts), so read on a
  // pace.
  nextSteps: (id: string, write: boolean, paced = false) =>
    read<NextStepsRead>(`/v1/goals/${id}/next-steps${write ? "" : "?write=false"}`, { on: ["goal"], goal: id, every: paced ? WRITING : undefined }),
  // Starts one goal from items of a goal's What's left (planner/start_items.py), each by its key: a suggestion's
  // id, or an issue's ref. stop: the stage the goal stops after. "plan" is "Plan it first", so the goal stops once
  // its plan is approved, until Build this plan; its plan then waits for the operator, or approves itself. "build"
  // is "Plan and build". already: the same items had started it.
  startFromItems: (id: string, items: string[], stop: Stage) =>
    send<{ goal_id: string; already: boolean }>(`/v1/goals/${id}/whats-left/goal`, { method: "POST", body: JSON.stringify({ items, stops_after: stop }) }, { changes: [{ kinds: ["goal", "needs"] }] }),
  goalIssuesChecked: (id: string) => read<GoalIssues>(`/v1/goals/${id}/issues`, { on: ["issue", "task", "goal"], goal: id }),
};

rowsAre("goal", goalsApi.goal);
