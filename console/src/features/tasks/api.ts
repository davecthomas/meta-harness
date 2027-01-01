import { listed, query, read, type Read, type Rows, send, type SendAbout } from "../../client";
import { rowsAre } from "../../data";
import type { MhEvent, Page, Task, TaskStage } from "../../api";
import type { Served } from "../../said";
import type { PlainLines } from "../../plainLines";
import type { CallProvenance } from "../../toolCalls";

// One review round on a task's pull request, from GET /v1/tasks/{id}/reviews.
export interface ReviewRound {
  round: number;
  verdict: "clean" | "changes";
  reviewer: string | null;
  head_sha: string | null;
  summary: string;
  // n numbers a round's findings from 1, and id is round.n. dismissed: who dismissed the finding and why, when an
  // operator did. outcome: fixed or not_fixed as the next round's reviewer judged it, dismissed, or none yet. Each
  // opens with the plain lines its pull request shows (PlainLines), and body is the reviewer's evidence as written.
  findings: (PlainLines & {
    n?: number;
    id?: string;
    path: string | null;
    line: number | null;
    body: string;
    dismissed?: { by: string | null; reason: string } | null;
    outcome?: "fixed" | "not_fixed" | "dismissed" | null;
  })[];
  review_url: string | null;
  reviewed_at: string | null;
  // The model call that made the review; null when it is not known.
  provenance?: CallProvenance | null;
  run_id: string | null;
  next: { kind: "fix" | "merged" | "reviewed_again" | "waiting" | "ended" | "under_way"; run_id?: string | null; attempt?: number; reason?: string | null };
}

// What planned an issue and what builds it, from GET /v1/goals/{id}/lanes (planner/lanes.py).

// An issue as a planning run names it. task_id: its build, or null while it has none.
export interface LaneIssue {
  ref: string;
  title: string | null;
  task_id: string | null;
}

// One planning run, or the review of the plan one wrote. version: the plan it wrote or read, null while it writes.
// started_at: when its task was made, so its time in the queue counts. ended_at: null while it runs. given: the issues
// it was given to plan. created: the issues its approved plan created.
export interface LaneRun {
  task_id: string;
  kind: "plan" | "plan_review";
  version: number | null;
  started_at: string;
  ended_at: string | null;
  given: LaneIssue[];
  created: LaneIssue[];
}

// runs: oldest first, each followed by the reviews of its plan. issue, task_id (its build) and left (why its goal no
// longer has it) are there when the answer is about one issue, and not for a run that plans several or none.
export interface IssueLanes {
  issue?: { ref: string; title: string | null };
  task_id?: string | null;
  runs: LaneRun[];
  left?: string | null;
}

// The fields of the events a task's path, its timeline and its terminal read, as the server records them
// (src/meta_harness/events/types.py). Each field a later version added is optional: an older event has none.

// A check that stopped before it finished, where no failure was the work's (pull_request_checks and merge_checks v2).
export interface StoppedCheckData {
  name: string;
  stop?: string;
  reason?: string;
  limit_seconds?: number | null;
  usual_seconds?: number | null;
  step?: string;
  started?: boolean;
}

// pull_request_checks: how a pull request's checks ended at a commit. v2 adds stopped (with its cause and checks) and
// replaced (a newer commit, head, holds the checks).
export interface ChecksPayload {
  head_sha?: string;
  state: string;
  failed?: string[];
  inherited?: string[];
  cause?: string;
  stopped?: StoppedCheckData[];
  head?: string;
}

// merge_checks: how a merge commit's checks ended. v2 adds the deploy check, the base's failures and the stops.
export interface MergeChecksPayload {
  merge_sha?: string;
  state: string;
  failed?: string[];
  deploy_check?: string;
  live?: boolean;
  inherited?: string[];
  cause?: string;
  stopped?: StoppedCheckData[];
}

// remedy_applied: one try of a remedy, in its own words. v2 is a run of checks again by the wait for a pull request's
// checks or the default branch's repair, with the checks it ran again by name.
export interface RemedyPayload {
  situation: string;
  remedy: string;
  try?: number;
  of?: number | null;
  outcome?: string;
  because?: string;
  did?: string;
  next?: string;
  checks?: string[];
}

// task_status_changed: the task's new status, its reason, and the server's words for it (v3 said). v4 adds a failed
// task's cause and next step, and v5 the title of the step a review loop stopped at when no review's findings stand.
export interface StatusPayload {
  from?: string;
  to: string;
  reason?: string | null;
  reason_kind?: string | null;
  said?: Partial<Served> | null;
  cause?: string | null;
  next?: string | null;
  summary?: string | null;
}

// task_driven: the Task Manager sent the task back, for its merge, its review loop or a whole new run, and why.
export interface DrivenPayload {
  action: string;
  why?: string;
}

// pull_request_summary: a summary that went into the pull request's description. v2 adds changed: false for a fix
// round's run that pushed nothing.
export interface SummaryPayload {
  fix_round?: number;
  source?: string;
  heading?: string;
  text?: string;
  changed?: boolean;
}

// A change to a repo's workflow files that waits for approval. digest names it exactly; diff is all of it.
export interface WorkflowChange { digest: string; files: string[]; diff: string }

// A change to Muxxy's own repo as its approver reads it, from GET /v1/tasks/{id}/approval (tasks/approval_api.py).
// needs and why: who may approve it, and why it waits. authors: everyone who steered it, as a page names them.
// head_sha: the commit these facts are for, which each press names. read_now: false when GitHub did not answer, so
// the facts are the last ones Muxxy read. protected_files: the files it touches that always wait for a sysadmin.
// approved: the last approval, with why it ended and the files that changed since. security_review.current: whether
// that review read the change as it is now, null when Muxxy cannot tell. presses: the buttons its reader has, in the
// order they show, and none while there is no head_sha.
export interface ChangeApproval {
  task_id: string;
  state: string;
  needs: string;
  why?: string;
  authors?: string[];
  pr_url?: string;
  head_sha?: string;
  read_now?: boolean;
  files?: { path: string; previous_path?: string | null; status?: string; additions: number | null; deletions: number | null }[];
  lines_added?: number;
  lines_removed?: number;
  protected_files?: string[];
  checks?: { state: string; failed: string[]; missing: string[] } | null;
  waits_since?: string | null;
  approved?: { by: string; yolo: boolean; at: string; head_sha: string; ended: string; changed_since: string[] } | null;
  sent_back?: { by: string; at: string; comment: string } | null;
  review?: ReviewRound | null;
  security_review?: { passed: boolean; summary: string; findings: { path?: string | null; line?: number | null; body?: string }[]; reviewer: string; reviewed_at: string; current?: boolean | null } | null;
  presses: string[];
}

// A task's pull request: the files it changes with their patches, from GET /v1/pulls/{task_id}/diff.
export interface PullDiff {
  repo: string;
  number: number;
  head_sha: string;
  state: string;
  files: { path: string; status: string; additions: number; deletions: number; patch: string | null }[];
}

// How a check ended, as the code host says it in Muxxy's terms (code_hosts.CheckRun): passed, failed (one of its own
// steps failed) or stopped (it did not finish). Null while it runs.
export type CheckEnded = "passed" | "failed" | "stopped" | null;

// One of the code host's checks on a commit. seconds: how long it ran, once done. usual_seconds: how long it
// took on the default branch's newest commit. skipped and neutral: a passed check that did not run its work.
// said: for a check that stopped, the server's sentence for how (said.py stopped_line), such as "Stopped at its
// 10-minute time limit.": the console keeps no words for a stop.
export interface PullCheck {
  name: string;
  status: "queued" | "in_progress" | "completed" | string;
  ended: CheckEnded;
  skipped?: boolean;
  neutral?: boolean;
  said?: string;
  started_at: string | null;
  completed_at: string | null;
  seconds: number | null;
  usual_seconds: number | null;
  url: string | null;
  // A merged task's run that a newer merge canceled or replaced: the newer run stands in for it, as it does
  // in the task's own wait. sha, ended and said are the replaced run's.
  replaced?: { sha: string; ended?: CheckEnded; said?: string } | null;
}

// One workflow on the commit, and the jobs of it that a check matched. needs: the other job ids a job waits
// on. checks: the check names that are that job, a matrix job having one per part. From the workflow file,
// which is where GitHub records what waits on what (code_hosts/check_flow.py).
export interface PullFlow {
  name: string;
  path: string;
  jobs: { id: string; needs: string[]; checks: string[] }[];
}

// The checks on the commit a task waits on, from GET /v1/pulls/{task_id}/checks: its pull request's head, or
// its merge commit once merged. usual_seconds: how long the wait usually is, the slowest check's. flows: the
// workflows those checks belong to, absent from a server that does not send them.
export interface PullChecks {
  repo: string;
  number: number;
  sha: string;
  of: "pull_request" | "merge";
  // The commit the task waits on now. A read that named an earlier commit has a sha that differs from it.
  newest?: string;
  // stopped: no check failed, and one stopped before it finished. failed says so at once, while others still run.
  state: "pending" | "passed" | "failed" | "stopped" | "none";
  passed: number;
  failed: string[];
  // The checks that stopped before they finished, which are no failure of the change. A server from before it sent
  // this named them among failed.
  stopped?: string[];
  // On a pull request's head, the failed checks that fail on the default branch too: not the change's to fix, so
  // they are not in failed, and a head whose every failure is one of these has passed. A server from before it
  // sent this counts them as failed.
  inherited?: string[];
  total: number;
  // GitHub has workflows for this commit that have not started: more checks are coming.
  waiting_to_start?: boolean;
  usual_seconds: number | null;
  checks: PullCheck[];
  flows?: PullFlow[];
}

// A task's attempts side by side, from GET /v1/pulls/{task_id}/attempts.
export interface AttemptsCompare {
  task_id: string;
  waiting: boolean;
  attempts: {
    attempt: number;
    run_id: string | null;
    candidate: string | null;
    decision: string;
    detail: string | null;
    // What an unfinished attempt's failure was, in words, when the server knows it (supervisor/explain.py).
    why?: string | null;
    spent_usd: string | null;
    files: { path: string; additions: number; deletions: number }[];
    patch: string;
    // Whether the task waits on this attempt to be picked. A server from before it sent this offers every finished one.
    pickable?: boolean;
  }[];
}

// What runs spent, in all and by kind (the task's own runs, reviews, fixes), with their turns and tokens.
// input_tokens: every input token the model read, cache writes included.
export interface SpendTotals {
  usd: string;
  // A task's report only: what the writing pass's rewrites of its posts cost, which no spend limit counts,
  // and that added to usd, the figure the Costs page gives for the task.
  writing_usd?: string;
  all_usd?: string;
  by_kind: Record<string, string>;
  runs: number;
  turns: number;
  input_tokens: number;
  cached_input_tokens: number;
  output_tokens: number;
}

export interface TaskSpend {
  task_id: string;
  max_usd: string | null;
  runs: {
    run_id: string | null;
    attempt: number;
    kind: string;
    tier: string | null;
    candidate: string | null;
    turns: number | null;
    model_calls: number | null;
    input_tokens: number | null;
    cached_input_tokens: number | null;
    output_tokens: number | null;
    usd: string;
    // What was decided as the run ended, with `canceled` for a run that was canceled. An older service sends none.
    decision?: string | null;
    status: string | null;
    end_reason: string | null;
  }[];
  totals: SpendTotals;
}

// What the supervisor last did, from GET /v1/supervisor. every_seconds 0: it is turned off.
export interface SupervisorState {
  every_seconds: number;
  last_pass: { at?: string; error?: string | null; failed_at?: string; looked_at?: number; errors?: string[]; owners?: Record<string, number> } | null;
  sweeps_failing?: Record<string, { at: string; errors: string[] }>;
  // Whether its last pass is older than it should be, or it has not finished one: the planner decides.
  late?: boolean;
  // The server's words for a failed pass, with `until` the next pass (said.py supervisor_failed); null when none.
  said?: Served | null;
}

// How often a task is read while an answer to its budget hold waits for its workflow: the scheduler's pass is a
// few seconds.
export const BUDGET_ANSWER_MS = 3_000;
// How often a task is read while the Task Manager is about to raise its limit or retry it: the buttons come back
// this long, at most, after its 2 minutes end with neither done.
export const MANAGER_CLAIM_MS = 10_000;

// The tasks feature's calls; src/api.ts spreads them into `api`.
// How often a pull request's checks are read again: while one still runs, and once all have ended.
export const CHECKS_GOING_MS = 5000;
export const CHECKS_ENDED_MS = 30_000;
// How often a change that waits for an approval is read again while its checks run.
export const APPROVAL_CHECKS_MS = 30_000;

// A page's rows, with one dropped or replaced: the total moves with a row that left.
export function pageWith<T>(page: Page<T>, items: unknown[]): Page<T> {
  return { items: items as T[], total: page.total - (page.items.length - items.length) };
}

// That a list of tasks is a list of rows, and which tasks belong in it, from the same parameters as its query.
// A filter only the service can work out gives no `holds`: that list is read again whenever a task changes.
function taskRows(params: { sort?: TaskSort; statuses?: string[]; stages?: TaskStage[]; goalId?: string; pr?: boolean; waiting?: boolean; hasIt?: string; q?: string }): Rows<Page<Task>> {
  const of = (page: Page<Task>) => page.items;
  // A sorted list is read again when a task changes, so the task moves to its new place.
  if (params.sort || params.waiting !== undefined || params.hasIt !== undefined || params.q) return { kind: "task", of, put: pageWith };
  return {
    kind: "task",
    holds: (task: Task) =>
      (!params.statuses?.length || params.statuses.includes(task.status)) &&
      (!params.stages?.length || (!!task.stage && params.stages.includes(task.stage))) &&
      (!params.goalId || task.goal_id === params.goalId) &&
      (params.pr === undefined || !!task.pr_url === params.pr),
    of,
    put: pageWith,
  };
}

// One press on a change that waits for an approval, for the commit the page showed. The answer is the task's row.
const press = (id: string, name: "yolo" | "review" | "send-back", body: { head: string; comment?: string }): [string, RequestInit, SendAbout] => [
  `/v1/tasks/${id}/approval/${name}`,
  { method: "POST", body: JSON.stringify(body) },
  { row: { kind: "task", id }, changes: [{ kinds: ["task"], task: id }, { kinds: ["needs"] }] },
];

// The columns `GET /v1/tasks` sorts by (`sort`, with `descending`).
export type TaskSort = "title" | "status" | "why_waiting" | "repo" | "pull_request" | "running_time" | "last_updated";

export const tasksApi = {
  tasks: (
    // pr: true for tasks with a pull request, false for tasks without one.
    // waiting: true for tasks waiting on an operator (held for budget).
    // hasIt: only the tasks the supervisor found this owner to have, longest in their situation first.
    // stages: only tasks in these stages (shown.py), as the Board's columns and the Tasks page's tabs read them.
    // ids: only these tasks, such as the ones the list of needs asks about (the Tasks page's Waits on you).
    params: { statuses?: string[]; stages?: TaskStage[]; goalId?: string; pr?: boolean; waiting?: boolean; hasIt?: "operator" | "supervisor" | "workflow" | "scheduler" | "planner" | "outside"; ids?: string[]; sort?: TaskSort; descending?: boolean },
    offset: number,
    limit: number,
  ): Read<Page<Task>> => {
    const pr = params.pr === undefined ? undefined : String(params.pr);
    return read<Page<Task>>(
      "/v1/tasks" + query({ status: params.statuses?.join(","), stage: params.stages?.join(","), goal_id: params.goalId, pr, waiting: params.waiting === undefined ? undefined : String(params.waiting), has_it: params.hasIt, ids: params.ids === undefined ? undefined : params.ids.join(",") || ",", sort: params.sort, descending: params.sort ? String(!!params.descending) : undefined, offset, limit }),
      { on: ["task"], goal: params.goalId, rows: taskRows(params) },
      (r: { tasks: Task[]; total: number }) => ({ items: listed<Task>(r, "tasks"), total: r.total }),
    );
  },
  task: (id: string) => read<Task>(`/v1/tasks/${id}`, { on: ["task"], task: id, row: "task" }),
  // The same task while an answer to its budget hold waits for its workflow, which takes it at the scheduler's next
  // pass and writes the task then. Read while the tab is out of view too: the page's line says what was sent.
  taskAnswered: (id: string) =>
    read<Task>(`/v1/tasks/${id}`, {
      on: ["task"],
      task: id,
      row: "task",
      always: true,
      every: { ms: BUDGET_ANSWER_MS, why: "the workflow takes a budget answer at the scheduler's next pass, and no event says when" },
    }),
  // The same task while the Task Manager is about to raise its limit (budget_request.manager.raising) or retry it
  // (retry.coming). Once its 2 minutes end with neither done, the Task API serves the person's buttons again with
  // the reason: it works that out on each read (moves.claim_passed).
  taskClaimed: (id: string) =>
    read<Task>(`/v1/tasks/${id}`, {
      on: ["task"],
      task: id,
      row: "task",
      every: { ms: MANAGER_CLAIM_MS, why: "the Task Manager's 2 minutes to raise a limit or retry end with no event when it does neither" },
    }),
  // One run's events, oldest first: its turns, for the run's step on the task's path.
  runEvents: (runId: string) =>
    read<MhEvent[]>("/v1/events" + query({ run_id: runId, from_position: 0, limit: 5000 }), { on: ["task"] }, (r: unknown) => listed(r, "events")),
  // The planning runs and the build of one issue, asked by the issue or by a run that plans it. An answer that names no
  // runs fails the read, and the page draws its own task alone.
  lanes: (goalId: string, of: { issue: string } | { run: string }) =>
    read<IssueLanes>(`/v1/goals/${goalId}/lanes` + query({ ...of }), { on: ["plan", "goal", "task", "issue", "needs"], goal: goalId }, (r: IssueLanes) => ({ ...r, runs: listed<LaneRun>(r, "runs") })),
  // The supervisor's last pass, how often it runs, and the goals whose latest sweep could not finish.
  supervisor: () =>
    read<SupervisorState>("/v1/supervisor", { on: ["health"], every: { ms: 60_000, why: "it says when the Task Manager last made a pass, which moves with no event" } }),
  reviews: (id: string) => read<ReviewRound[]>(`/v1/tasks/${id}/reviews`, { on: ["task"], task: id }, (r: unknown) => listed(r, "rounds")),
  pullDiff: (taskId: string) => read<PullDiff>(`/v1/pulls/${taskId}/diff`, { on: ["task"], task: taskId }),
  // going: whether a check still runs, which sets how often the checks are read again.
  // sha: an earlier commit of the pull request, or its merge commit; none reads the newest.
  // past: the task no longer waits on that commit, or has ended. Once its checks have all ended it has no pace, since
  // only a step the task records changes them. A replaced commit's runs can still be going: until they end, the pace
  // stays.
  pullChecks: (taskId: string, going = true, sha?: string | null, past = false) =>
    read<PullChecks>(`/v1/pulls/${taskId}/checks${sha ? query({ sha }) : ""}`, {
      on: ["task"],
      task: taskId,
      every: going
        ? { ms: CHECKS_GOING_MS, why: "the checks run on GitHub, and this read is how the page follows them" }
        : past ? undefined : { ms: CHECKS_ENDED_MS, why: "no event says that a person pushed a commit, or ran a check again on GitHub" },
    }),
  commentOnLines: (taskId: string, body: { path: string; line: number; start_line: number | null; body: string }) =>
    send<{ url: string }>(`/v1/pulls/${taskId}/comments`, { method: "POST", body: JSON.stringify(body) }, { changes: [{ kinds: ["task"], task: taskId }] }),
  messageTask: (id: string, text: string, when: "next_turn" | "after_stop" | "stop" | "choose") =>
    send<{ message_id: number }>(`/v1/tasks/${id}/messages`, { method: "POST", body: JSON.stringify({ text, when }) }, { changes: [{ kinds: ["task"], task: id }] }),
  // Muxxy's answer to a question about a task, from the task's record, between its runs.
  askTask: (id: string, question: string) =>
    send<{ question: string; answer: string; in_record: boolean }>(`/v1/tasks/${id}/questions`, { method: "POST", body: JSON.stringify({ question }) }, { changes: [{ kinds: ["task"], task: id }] }),
  setAttempts: (id: string, count: number) => send<Task>(`/v1/tasks/${id}/attempts`, { method: "POST", body: JSON.stringify({ count }) }, { row: { kind: "task", id }, changes: [{ kinds: ["needs"] }] }),
  attempts: (taskId: string) => read<AttemptsCompare>(`/v1/pulls/${taskId}/attempts`, { on: ["task"], task: taskId }),
  // An operator's word on a review its task holds for them: dismiss a finding with why, or go on to the fix now.
  // Each changes the task's review rounds too, which the task's change reads again.
  dismissFinding: (id: string, round: number, finding: number, reason: string) =>
    send<Task>(`/v1/tasks/${id}/reviews/${round}/findings/${finding}/dismiss`, { method: "POST", body: JSON.stringify({ reason }) }, { row: { kind: "task", id }, changes: [{ kinds: ["task"], task: id }, { kinds: ["needs"] }] }),
  // An operator's own review: take the round over, give it back, or give the verdict it waits for.
  claimReview: (id: string) => send<Task>(`/v1/tasks/${id}/review/claim`, { method: "POST" }, { row: { kind: "task", id }, changes: [{ kinds: ["needs"] }] }),
  releaseReview: (id: string) => send<Task>(`/v1/tasks/${id}/review/release`, { method: "POST" }, { row: { kind: "task", id }, changes: [{ kinds: ["needs"] }] }),
  reviewVerdict: (id: string, body: { verdict: "clean" | "changes"; keep: number[]; findings: { body: string; path?: string; line?: number }[] }) =>
    send<Task>(`/v1/tasks/${id}/review/verdict`, { method: "POST", body: JSON.stringify(body) }, { row: { kind: "task", id }, changes: [{ kinds: ["needs"] }] }),
  proceedReview: (id: string, round: number) =>
    send<Task>(`/v1/tasks/${id}/reviews/${round}/proceed`, { method: "POST" }, { row: { kind: "task", id }, changes: [{ kinds: ["task"], task: id }, { kinds: ["needs"] }] }),
  // Where the task's money went: its runs, with their turns, tokens and cost.
  taskSpend: (id: string) => read<TaskSpend>(`/v1/tasks/${id}/spend`, { on: ["task", "spend"], task: id }),
  clearTask: (id: string) => send<Task>(`/v1/tasks/${id}/clear`, { method: "POST" }, { row: { kind: "task", id }, changes: [{ kinds: ["needs"] }] }),
  // Sends an ended task back to the queue. max_usd: the spend limit for the retry's runs. Left out, the task keeps
  // its own, which the server holds: a page that has not read the task sends none rather than guess it.
  // stronger: its next runs on the complex tier, a stronger model.
  retryTask: (id: string, max_usd?: number, stronger = false) =>
    send<Task>(`/v1/tasks/${id}/retry`, { method: "POST", body: JSON.stringify({ ...(max_usd === undefined ? {} : { max_usd }), ...(stronger ? { complexity: "high" } : {}) }) }, { row: { kind: "task", id }, changes: [{ kinds: ["needs"] }] }),
  // Starts a task with a pull request over: the pull request is closed and the task runs fresh from the base.
  // max_usd: as for a retry. Left out, the task keeps its own.
  restartTask: (id: string, max_usd?: number) =>
    send<Task>(`/v1/tasks/${id}/restart`, { method: "POST", body: JSON.stringify(max_usd === undefined ? {} : { max_usd }) }, { row: { kind: "task", id }, changes: [{ kinds: ["needs"] }] }),
  // Closes and reopens the task's pull request, so the code host starts its checks again from nothing. For a pull
  // request Muxxy closed and GitHub would not reopen, it reopens it and sends the task back through its checks.
  restartChecks: (id: string) => send<{ task_id: string; restarted: boolean }>(`/v1/tasks/${id}/restart-checks`, { method: "POST" }, { changes: [{ kinds: ["task"], task: id }, { kinds: ["needs"] }] }),
  // Asks for the task's pull request to be merged through the merge queue. head: the commit the page showed, for a
  // change that waits for this person's approval: the merge is refused when the pull request got a commit since.
  mergeTask: (id: string, head?: string) =>
    send<Task>(`/v1/tasks/${id}/merge`, { method: "POST", ...(head ? { body: JSON.stringify({ head }) } : {}) }, { row: { kind: "task", id }, changes: [{ kinds: ["needs"] }] }),
  // What the approver of a change to Muxxy's own repo reads, and their other presses. going: whether its checks
  // still run, or GitHub has not answered, which this read follows.
  taskApproval: (id: string, going = false) =>
    read<ChangeApproval>(`/v1/tasks/${id}/approval`, {
      on: ["task"],
      task: id,
      every: going ? { ms: APPROVAL_CHECKS_MS, why: "the checks run on GitHub, and no event says how they stand while the change waits, or that GitHub answers again" } : undefined,
    }),
  // One more review with its fixes, and then the merge.
  approveYolo: (id: string, head: string) => send<Task>(...press(id, "yolo", { head })),
  // A new review, and then it waits again.
  reviewAgain: (id: string, head: string) => send<Task>(...press(id, "review", { head })),
  // Back to its author, with why.
  sendChangeBack: (id: string, head: string, comment: string) => send<Task>(...press(id, "send-back", { head, comment })),
  // An operator's answer to a task held for budget: raise (with a new limit, or none to look again) or end.
  // The change to the repo's workflow files a task's push waits with, and the approval of exactly that change.
  workflowChange: (id: string) => read<WorkflowChange>(`/v1/tasks/${id}/workflow-change`, { on: ["task"], task: id }),
  approveWorkflowChange: (id: string, digest: string) =>
    send<Task>(`/v1/tasks/${id}/workflow-change/approve`, { method: "POST", body: JSON.stringify({ digest }) }, { row: { kind: "task", id }, changes: [{ kinds: ["needs"] }] }),
  decideBudget: (id: string, action: "raise" | "end", max_usd?: number) =>
    send<Task>(`/v1/tasks/${id}/budget`, { method: "POST", body: JSON.stringify({ action, ...(max_usd ? { max_usd } : {}) }) }, { row: { kind: "task", id }, changes: [{ kinds: ["needs", "spend"] }] }),
  cancelTask: (id: string) =>
    send<Task>(`/v1/tasks/${id}/cancel`, { method: "POST", body: JSON.stringify({ reason: "canceled from the console" }) }, { row: { kind: "task", id }, changes: [{ kinds: ["needs"] }] }),
};

rowsAre("task", tasksApi.task);
