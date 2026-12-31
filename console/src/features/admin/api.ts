import { ApiError, SAVES_NOTHING, listed, query, read, send, type SendAbout, shows } from "../../client";
import type { Task } from "../../api";
import type { SizeMark } from "../performance/api";
import { viewerZone } from "../../display";
import type { TrustLevelName } from "../settings/api";

// One log entry, as the Logs page shows it, with the whole Cloud Logging entry.
export interface LogEntry {
  time: string;
  service: string;
  severity: string;
  message: string;
  entry: Record<string, unknown>;
}

// A page of log entries (GET /v1/admin/logs): `next` reads the next older page, null when none is left.
export interface LogPage {
  entries: LogEntry[];
  next: string | null;
  start: string;
  end: string | null;
  units: string[];
}

// One of the console's users, as the Users page shows it.
export interface ConsoleUser {
  email: string;
  role: "admin" | "muxxy_dev" | "user";
  status: "invited" | "active" | "deprovisioned";
  invited_by: string;
  // The first name Google gave at the user's last sign-in; none until they sign in after it was first kept.
  first_name?: string | null;
  invited_at: string;
  last_sign_in_at: string | null;
  // When the invite email was last copied from the invite dialog (planner/users.py invite_sent): the press, not the
  // delivery. Null until then. Absent from a planner from before this change.
  invite_sent_at?: string | null;
  // For a Muxxy dev only: their trust level, and their score, the percent of their reviewed changes that were
  // approved, once enough of them were reviewed. Null for anyone else.
  trust_level?: TrustLevelName | null;
  trust_share?: number | null;
}

// One decision on a Muxxy dev's change (planner/trust.py). outcome: approved, sent_back, withdrawn, reverted,
// mark_removed or started_over. task_id, title and change (its pull request) are null for one about no change, and
// title once its task is gone. why: why it was reviewed (features/tasks/approvalWords.ts). reason: what a revert, a mark or a
// start over was for. counts: whether it counts toward their score now.
export interface TrustEntry {
  id: number;
  outcome: string;
  task_id: string | null;
  title: string | null;
  change: string | null;
  why: string | null;
  reason: string;
  decided_by: string;
  yolo: boolean;
  at: string;
  counts: boolean;
}

// A Muxxy dev's merged change. reviewed_by: who approved it, null when nobody read it first. reverted: whether it is
// marked as reverted.
export interface TrustChange {
  change: string;
  task_id: string;
  title: string | null;
  reviewed_by: string | null;
  merged_at: string;
  reverted: boolean;
}

// A Muxxy dev's trust record, newest first in both lists. share: their score in percent, null until enough of their
// changes were reviewed. bar: the percent that makes them trusted.
export interface TrustRecordAnswer {
  email: string;
  level: TrustLevelName;
  share: number | null;
  bar: number;
  entries: TrustEntry[];
  changes: TrustChange[];
}

// One reviewer's row on the Reviewers page (GET /v1/reviewers).
export interface ReviewerRow {
  reviewer: string;
  rounds: number;
  findings: number;
  fixed: number;
  not_fixed: number;
  dismissed: number;
  never_judged: number;
  cost_usd: string;
}

// One line that logged a cause, as its card's technical details list it (health/causes.py).
export interface HealthPlace {
  signature: string;
  service: string;
  level: string;
  path: string;
  line: number | null;
  message: string;
  search: string;
  counts: { hour: number; day: number; week: number };
  last_seen: string;
}

// The planner identifies every member of the group the person saw, in the order it served them.
export type HealthSelection = { generation: string; key: string; episode: string; revision: number }[];

// One problem the services logged, as the Health page shows it (GET /v1/sysadmin/health).
export interface HealthProblem {
  signature: string;
  selection?: HealthSelection;
  // A slowdown has one heading. Only its individual routes have commands.
  routes?: HealthProblem[];
  evidence?: { reads: number; slow: number } | null;
  service: string;
  logger: string;
  level: string;
  path: string;
  line: number | null;
  message: string;
  kind: string;
  // Whether a sysadmin chose its kind, which every sweep keeps over the rules'.
  kind_chosen: boolean;
  priority: "critical" | "high" | "normal" | null;
  peak_priority?: string | null;
  freshness?: "active" | "watching" | "expired" | "unknown";
  freshness_reason?: string;
  last_known?: { status: string; end: string; priority: string | null } | null;
  observed_through?: string;
  state: string;
  // Before freshness, applies=false meant the problem had ended. With freshness it means only "not active".
  applies?: boolean;
  applies_reason?: string;
  first_seen: string;
  last_seen: string;
  counts: { hour: number; day: number; week: number };
  tasks: string[];
  // What the tasks it named have spent, in dollars, as a decimal string: a stuck task's cause, by its cost.
  tasks_usd?: string;
  goals: string[];
  // For a work problem, the task or goal it is listed under.
  under: string;
  dismissed: { for: string; until: string | null; reason: string; by: string } | null;
  // What the Logs page searches for to show it.
  search: string;
  // A few plain sentences on what broke and what it affects, for every problem not dismissed; empty until the
  // planner writes one.
  summary: string;
  // What happens next, written by the planner from where the problem stands now; shown with a summary.
  next_step: string;
  // What a setup or outage problem is about, when its record says: the card's heading and what to do about it,
  // both written by code. Every line that logged the cause is on this one card, with its counts added up, and a
  // press on the card acts on all of them (health/causes.py). places: those lines, the newest first.
  cause?: { key: string; title: string; remedy: string };
  places?: HealthPlace[];
  // A task's own failure that many tasks shared: filed for a person to fix, never fixed by Muxxy.
  pattern?: boolean;
  // Whether it needs the sysadmin's attention, as the planner decides it: the Health page's first view.
  attention: boolean;
  // The buttons its row offers, best first, as the planner ranks them (health/moves.py). send: Send to the
  // self-healing goal, on a filed problem that waits for a sysadmin.
  buttons: ("open_fix" | "send" | "file_issue" | "dismiss" | "undismiss" | "kind" | "open_logs")[];
  // Where a setup problem is fixed, as its log call named it, and the button for it: `to` is a console path,
  // `href` a page outside Muxxy (health/destination.py). Absent while none is named.
  fix_at?: string | null;
  open_fix?: { label: string; to?: string; href?: string };
  // The move the planner recommends, filled on the card, and the facts it chose it from (why_first is empty when
  // one move is offered alone).
  recommended?: string;
  why_first?: string;
  // What a suggested problem's badge says, agreeing with the filled button: Fix first, Suggested for an issue or
  // Watching (health/moves.py). Empty in any other state, whose badge says its state.
  standing?: string;
  // Its week in six-hour steps, the step its fix deployed in this week, and one word on its course with the rates
  // behind it (health/trend.py).
  trend?: { points: number[]; fix_at: number | null; word: string; tone: "attention" | "good" | "plain"; rates: string };
  // Why it waits for a sysadmin, so its issue goes without System health's label (health/store.py auto_hold); empty
  // when it does not. Its row offers Send to the self-healing goal beside it.
  held: string;
  // The issue it is filed as, once it is.
  // closed_as: how the tracker closed it ("done" or "wont_do"), empty while open. missing: the tracker no longer
  // has it, so the row offers File issue again.
  // held_by: another open goal that holds it and works on it, so it is not sent to the self-healing goal.
  issue: { ref: string; url: string; closed_as: string; missing: boolean; held_by: string } | null;
  // Why its last filing failed, and whether an automatic pass left it unfiled.
  filing_error: string;
  filing_waits: boolean;
  // The goal that holds its issue while a fix is under way: the one that watches System health's label, a person's
  // goal, or one System health started before that goal. Empty when none does.
  goal_id: string;
  // The task for its issue, which the card links: the one working on it while it is fixing, the one whose merge is
  // its fix, or the last one that ended without a merged change. Empty before any.
  task_id: string;
  // The last goal whose work on its issue ended without a fix, which sent it back to filed. status: how the goal
  // ended, "dropped" when it let the issue go, or how the issue's task ended when task_id names one. says: what the
  // card says of that work, after the task or the goal it names.
  goal_ended: { id: string; status: string; at: string | null; says: string } | null;
  // Its fix while one is merged and followed (fix merged, verified, regressed): the merge, the deploy that holds it
  // (deploy_note says what it waits for, or what the deploy time rests on; assumed: no deploy could be seen, so the
  // merge time stands for it), and its verification. Null in any other state.
  fix: {
    sha: string;
    pr_url: string;
    merged_at: string | null;
    deploy_check: string;
    deployed_at: string | null;
    deploy_note: string;
    assumed: boolean;
    verified_at: string | null;
  } | null;
  // How many times it came back after a deployed fix (which holds it for a sysadmin until one sends it), and when
  // and how often it last did.
  regressed: { count: number; at: string | null; seen: number };
  // Why it was filed again after a merged fix: it came back (regressed), or its deploy never passed (stale).
  refiled: "" | "regressed" | "stale";
  // What the tracker or the code host refused a fix's step with, or how the step went on without them.
  fix_error: string;
  // What the check of its code found (health/assess.py): bug, not_a_bug (no fault in Muxxy) or unsure, what its log
  // line reports (its summary once checked), why, and the code it cites as path:line. Null before any check.
  check?: { verdict: "bug" | "not_a_bug" | "unsure"; reports: string; reason: string; cites: string[]; at: string | null } | null;
  // What an approved plan of the Self-healing system goal said when it left its issue out. Null when none did.
  left_out?: { reason: string; goal_id: string; at: string | null } | null;
}

// One check of Muxxy's own events (health/event_checks.py). good: null while the check cannot tell. at: when it
// looked, or when its problem was last logged. says: the problem's own words, or why the check cannot tell.
// signature: the problem's card, empty when there is none.
export interface EventCheck {
  good: boolean | null;
  at: string | null;
  says: string;
  signature: string;
}

// A repeating pass of the planner: the event types that wake it, or why no event can, how many turns an event and
// the timer started, when the last one started, and why it failed when it did.
export interface PassStatus {
  name: string;
  on: string[];
  why: string;
  by_event: number;
  by_timer: number;
  last_ran: string | null;
  last_error: string;
}

// The Health page's Events part. seconds: how long the last event the planner sent took to come back.
export interface HealthEvents {
  arrival: EventCheck & { seconds: number | null };
  loss: EventCheck;
  changes: EventCheck;
  passes: PassStatus[];
}

// Muxxy Health in brief (GET /v1/sysadmin/health-brief, health/brief.py): how many problems of one kind are in one
// service and one state. service: empty for a setup problem, which is no service's.
export interface HealthLine {
  kind: "defect" | "setup";
  service: string;
  state: string;
  count: number;
  last_seen: string | null;
}
export interface HealthBrief {
  lines: HealthLine[];
  incomplete?: boolean;
}

export interface HealthList {
  problems: HealthProblem[];
  // Problems quiet for over a week, kept for a sysadmin's choice (a kind, or a dismissal for good), or for an open
  // issue left without System health's label.
  quiet: HealthProblem[];
  // The repo the services' code is in, for a link to the line that logged a problem; empty while none is set.
  repo: string;
  // The label of each issue System health files, unless a sysadmin decides on its fix. No setting holds it.
  label: string;
  suggestions: boolean;
  // What a problem's kind and a dismissal's time are picked from.
  kinds: string[];
  dismiss_for: string[];
  // How a suggested defect is filed: by its File issue button (ask), by the planner (automatic), or not at all
  // (off). off_because: the planner's one short sentence for the page, already plain words, naming what to set and
  // which settings to fix; empty while filing is on.
  filing: { mode: "ask" | "automatic" | "off"; off_because: string };
  // The title of each task and goal a problem names, by its id, with a task's short name after its title: what the
  // page's search finds a problem by.
  titles: Record<string, string>;
  // Why summaries wait, and the configuration kind that lifts it; empty when none waits.
  summaries_wait: { why: string; config: string };
}

// The Self-healing system: what New goal's card sets, and the open goal that watches System health's label
// (GET /v1/sysadmin/self-healing, planner/self_healing.py). repo is Muxxy's own, empty while the registry lacks it.
export interface SelfHealing {
  label: string;
  title: string;
  tracker: string;
  project: string;
  repo: string;
  // The open goal that watches the label, or null when none does. in_progress: its issues with a task not over,
  // null when the tasks could not be read. spent_usd: what it spent this month; max_usd: its budget per month.
  goal: { id: string; title: string; status: string; autonomy: "ask" | "standard" | "full" | "yolo"; in_progress: number | null; spent_usd: string | null; max_usd: string | null } | null;
}

// What the work in a range cost on Muxxy, and what the same work would have cost on each other coding harness
// (GET /v1/costs/harnesses, costs/compare.py). Every amount is in dollars, and each daily list has one amount for
// each of `days`. Asked with source "model", Muxxy's amounts are its AI calls alone and the days run to the day
// asked for. Otherwise they add the cloud bill, and the days end at the last full day the bill covers (asked_to is
// the day asked for), and are empty when it does not reach the first day yet.
export interface HarnessCost {
  name: string;
  plan: string;
  model: string;
  seats: number;
  seat_month_usd: string;
  daily: number[];
  total: number;
  // Its total over Muxxy's, less one: 0.62 for 62% more. Null when Muxxy spent nothing.
  more: number | null;
}

export interface HarnessCompare {
  from: string;
  to: string;
  asked_to: string;
  days: string[];
  muxxy: { daily: number[]; total: number; ai: number; cloud: number };
  users: number;
  harnesses: HarnessCost[];
  cloud_connected: boolean;
  // The changes of the servers in these days, which the running total draws as lines.
  marks?: SizeMark[];
}

// What Muxxy costs with one number of added servers (GET /v1/costs/scale, costs/scale.py): the task sandboxes they and the
// main server run, what all the servers cost per month, and what Muxxy costs in all.
export interface ServersCost {
  servers: number;
  slots: number;
  servers_per_month: number;
  per_month: number;
  // Null when no task's pull request merged in the days.
  per_task: number | null;
}

// Each number of added servers, from 0 to the most the limit allows. now: the same for the servers there are, which may be
// more than the limit allows until a deploy removes some. pick: the number Muxxy would have, null while nothing says what
// the work needs. other_per_month: everything but the servers. unpriced: a server's machine type that Machine prices has no
// price for, which leaves no rows and no now, "" when each has one.
export interface ServersModel {
  rows: ServersCost[];
  now: ServersCost | null;
  pick: number | null;
  other_per_month: number;
  unpriced: string;
}

// What a button of the servers did (costs/by_hand.py): whether it started a deploy, and why GitHub would not start it
// when it would not. A server that still holds tasks starts none yet.
export interface ServersChanged {
  started: boolean;
  why: string;
}

// What a button asks for, one of these: so many more servers, one to remove or to keep, the deploy for what is asked for
// already, or the most to spend on added servers per month.
export type ServersAsked = { add: number } | { remove: string } | { keep: string } | { now: true } | { limit: number } | { raise_to: number };

// What the Scale and cost page reads: the cost model, with what it is made of, from the last 7 full days the bill covers,
// then the demand and where the servers stand.
export interface Scale {
  from: string;
  to: string;
  cloud_connected: boolean;
  ai_usd: number;
  cloud_usd: number;
  compute_engine_usd: number;
  delivered: number | null;
  region: string;
  // The deploys of Muxxy's own repo on GitHub; "" when the repo is not known.
  deploys_url: string;
  // Null while what the main server runs is not known. A planner from before added servers leaves it out.
  by_servers?: ServersModel | null;
  // What the servers' demand was, day by day.
  demand?: VmDemand;
  // Null with no recorded day or no limit to count against. A planner from before the figure leaves it out.
  headroom?: Headroom | null;
  // Where adding and removing servers stands.
  autoscale?: AutoscaleStanding;
  memory?: VmMemory;
  resizes?: ServersChange[];
}

// Where adding and removing servers stands (costs/autoscale.py): "" when the servers hold the work; "off_more" and
// "off_less" when it needs more or fewer and auto-scaling is off, "more" and "less" when Muxxy is about to ask; "days"
// for one to remove once every day has a record; "adding" and "removing_now" while a deploy does it, "add_waits" and
// "remove_waits" for the next deploy, and "removing" while the server still holds tasks; "replacing" for a server that
// takes another's place; "limit" and "no_type" when the limit or Machine prices allows none; and "failed".
export type ServersCase =
  | "" | "off_more" | "off_less" | "more" | "less" | "days" | "adding" | "add_waits" | "removing" | "remove_waits"
  | "removing_now" | "replacing" | "limit" | "no_type" | "failed";

// A server by its name in Google Cloud, which a send takes, and the one people read.
export interface NamedServer {
  key: string;
  name: string;
}

// Auto-scaling, its limit and the servers (costs/autoscale.py served). limit: the most to spend on added servers per
// month, null when it cannot be read, and up_to: how many servers it holds. more: how many servers `waits` is about.
// goes, comes: the servers that go and the ones that are new, and tasks: how many still run on the first. after: when
// Muxxy starts the deploy by itself. raise_to: the lowest limit that holds what the work needs, null when none may.
// needed: the task sandboxes the work needs, its spare room among them. can_run, usd_per_month: what the servers there
// are run and cost together. server: what one more is, null when Machine prices has no type for one. room_for_one:
// whether the limit holds it.
export interface AutoscaleStanding {
  on: boolean;
  limit: number | null;
  up_to: number;
  waits: ServersCase;
  more: number;
  goes: NamedServer[];
  comes: NamedServer[];
  tasks: number;
  after: string | null;
  tries: number;
  raise_to: number | null;
  needed: number | null;
  days_read: number;
  can_run: number | null;
  usd_per_month: number | null;
  server: { machine_type: string; slots: number; usd_per_month: number } | null;
  room_for_one: boolean;
}

// Who asked, for what Muxxy asked for by itself (costs/restart.py AUTO).
export const AUTO_SCALING = "auto-scaling";

// What fills the VM now (GET /v1/costs/scale/now, costs/vm_use.py): the sandboxes alive, the most that may be (null
// when the setting cannot be read), what waits for one, and the drain while one is on. longest_wait_since: when the
// longest of the waits began, null when nothing waits. until: when the drain ends by itself, null when no time is known.
export interface VmNow {
  sandboxes: number;
  limit: number | null;
  waiting: number;
  longest_wait_since: string | null;
  tasks_in_flight: number;
  drain: { by: string; why: string; since: string; until: string | null } | null;
}

// How a server stands (scheduler/servers.py State).
export type ServerState = "ready" | "starting" | "updating" | "finishing" | "not_answering" | "not_ready";

// What a task sandbox is used for, or waits for one: its task (null when it is gone), the name of its goal's owner, and
// since when it is in use or waits. base_check: it checks the repo's default branch for the task, which has a second
// one for its run.
export interface SandboxRun {
  run_id: string;
  since: string;
  task: Task | null;
  owner: string | null;
  base_check?: boolean;
}

// One server that runs task sandboxes. key: its name in Google Cloud, MAIN_SERVER for the main one. room: the most it
// runs at once, null when it has no limit or has not said yet. usd_per_month: null when its machine type has no price.
// why: what makes it not ready. A reader of no other user is sent neither why nor runs.
export interface TaskServer {
  key: string;
  name: string;
  usd_per_month: number | null;
  machine_type: string;
  room: number | null;
  state: ServerState;
  in_use: number;
  why?: string;
  runs?: SandboxRun[];
}

// The main server's key, which no button removes.
export const MAIN_SERVER = "control";

// Every server and what waits for a task sandbox, next to start first (GET /v1/costs/scale/servers,
// costs/server_use.py).
export interface TaskServers {
  servers: TaskServer[];
  // The first of what waits, and how many wait in all, as the page's tile counts them.
  waiting?: SandboxRun[];
  waiting_total?: number;
}

// One UTC day's demand (costs/sizing.py): the most sandboxes work wanted for `minutes` minutes in a row, in its two
// parts, the slots the VM had, and the minutes any work waited for a sandbox.
export interface VmDemandDay {
  day: string;
  recorded: boolean;
  demand: number;
  alive: number;
  waiting: number;
  slots: number | null;
  waited_minutes: number;
}

// The slots work needs, and the ones Muxxy keeps room for: with that many percent more, rounded up to a whole sandbox.
// The spare is absent from a planner that has yet to restart on the version that serves it (withSpare).
export interface SlotsNeeded {
  slots_needed: number;
  spare_percent?: number;
  slots_with_spare?: number;
}

// The days the size is worked out from, oldest first, the slots they need, the days those came from, and the rule: a
// level counts once it holds for `minutes` minutes on `repeat_days` days, no two of them next to each other.
export interface VmDemand extends SlotsNeeded {
  days: VmDemandDay[];
  came_from: string[];
  minutes: number;
  repeat_days: number;
  days_read: number;
  days_recorded: number;
  marks: SizeMark[];
}

// How much room for task sandboxes the busiest of the last `days` days left free (costs/headroom.py). percent: the share
// of `room`, the most task sandboxes at once now, that `busiest`, the most work wanted in those days, left free. low:
// the room no longer holds the busiest and the spare Muxxy keeps. per_day: how fast the share moves, in percent per day,
// null with one day alone.
export interface Headroom {
  percent: number;
  busiest: number;
  room: number;
  days: number;
  low: boolean;
  per_day: number | null;
}

// The memory runs used in the days the demand is read from: the most one used, what is kept for each, and how many
// sandboxes reached their own limit.
export interface VmMemory {
  runs: number;
  most_bytes: number | null;
  kept_bytes: number;
  at_limit: number;
}

// One change of the servers, or an ask for one (costs/resizes.py). added, removed: their names, both empty for a change
// of the main server's machine type, from before added servers. slots: the task sandboxes the servers run from then on,
// null for an ask that is not done. asked_by and tries are null for one nobody asked for on the page, and asked_by is
// absent for a viewer who reads no other user. outcome is null while it waits for a deploy.
export interface ServersChange {
  at: string;
  added: string[];
  removed: string[];
  machine_type: string;
  from_machine_type: string | null;
  slots: number | null;
  asked_by?: string | null;
  outcome: "done" | "failed" | "replaced" | "canceled" | null;
  tries: number | null;
}

// The invite's words as the planner keeps them: the sysadmin's, or the ones Muxxy ships with.
export interface InviteWords {
  subject: string;
  body: string;
  shipped?: boolean;
  saved_by?: string | null;
  saved_at?: string | null;
  placeholders?: string[];
}

// The privacy policy or the terms of service, as the sysadmin writes it (planner/public_pages.py).
export interface PublicPage {
  name: string;
  title: string;
  path: string;
  body: string;
  shipped: boolean;
  saved_by: string | null;
  saved_at: string | null;
}

// One user as the sysadmin sees them: who they are and how much they use. Counts only, never their work.
export interface UserStats {
  email: string;
  role: string;
  status: string;
  invited_at: string | null;
  last_sign_in_at: string | null;
  goals: number;
  open_goals: number;
  tasks: number;
  running_tasks: number;
  spent_usd: string;
  key_providers: string[];
  github_login: string | null;
}

// Muxxy's own work on the problems it logged: the sysadmin goals, which count toward no user.
export type SystemStats = Pick<UserStats, "goals" | "open_goals" | "tasks" | "running_tasks" | "spent_usd">;

export interface UserStatsAnswer {
  // own: the viewer reads no other user, so users holds their row alone. Absent from an older planner, which
  // serves everyone's.
  scope?: "all" | "own";
  users: UserStats[];
  // Absent under the scope own.
  system?: SystemStats;
  totals: { users: number; signed_in: number; open_goals: number; running_tasks: number; spent_usd: string };
  // How full the deployment is. sandboxes: the most it runs at once, null when it sets no limit.
  capacity?: { sandboxes_in_use: number; sandboxes: number | null; waiting_for_sandbox: number };
}

// One figure the User activity tab draws (planner/user_activity.py). unit: how its values read and add up: a count,
// dollars, or users active in a bucket, whose total over a span counts each user once. by_type: it is served by goal
// type too.
export interface ActivityFigure {
  key: string;
  label: string;
  unit: "count" | "usd" | "users";
  by_type: boolean;
}

// One user's figures, or System's ("system", Muxxy's own goals): each figure's value in each bucket (values), and for
// a figure served by goal type, each type's (by_type). Counts and sums only, never their work.
export interface UserFigures {
  user: string;
  values: Record<string, number[]>;
  by_type: Record<string, Record<string, number[]>>;
}

// GET /v1/sysadmin/users/activity: each user's use of Muxxy and System's, from the first record (from) to today (to),
// a day, a week or a month to a bucket by how long that is. The figures and the goal types come in the order the tab
// offers them, and the users by email with System last. One with nothing to count is left out.
export interface UserActivityAnswer {
  bucket: "day" | "week" | "month";
  from: string;
  to: string;
  buckets: string[];
  figures: ActivityFigure[];
  goal_types: { key: string; label: string }[];
  users: UserFigures[];
  // The Muxxy devs' trust scores in percent (planner/trust_over_time.py). bar: the score that makes a dev trusted.
  // trusted: how many are now. shares: each dev's score at the end of each bucket, null before they had one.
  trust?: { bar: number; trusted: number; devs: { user: string; level: TrustLevelName; shares: (number | null)[] }[] };
}

// The pages' answer with one page as a send answered it. Before the pages are read, one page makes no answer: they
// are read whole.
const withPage = (page: PublicPage, found: { pages: PublicPage[]; max_chars: number } | null) =>
  found && { ...found, pages: found.pages.map((p) => (p.name === page.name ? page : p)) };

// The pace of the two reads that say what the task sandboxes are used for: one pace, so the tile and the servers' boxes
// agree. It is how often the scheduler looks at each server (scheduler/servers.py LOOK_SECONDS).
const SANDBOXES_PACE = { ms: 15_000, why: "no event says that a server stopped, or that another user's task got a task sandbox" };

export const HEALTH_PACE = { ms: 60_000, why: "a stalled health check or event stream may send no change" };

// The old endpoints for File, Send and Undo took no body.
const selectionBody = (selection?: HealthSelection): string | undefined => selection === undefined ? undefined : JSON.stringify({ selection });

// A Muxxy dev's trust record, and the sends that change it. Each answers the whole record, which shows at once.
const trustRecord = (email: string) => read<TrustRecordAnswer>(`/v1/admin/users/${encodeURIComponent(email)}/trust`, { on: ["users"] });
const changesTrust = (email: string, path: string, method: "POST" | "DELETE"): [string, RequestInit, SendAbout] => [
  `/v1/admin/users/${encodeURIComponent(email)}/trust/${path}`,
  { method },
  { changes: [{ kinds: ["users"] }], shows: shows(trustRecord(email), (now: TrustRecordAnswer) => now) },
];

// The admin feature's calls; src/api.ts spreads them into `api`.
export const adminApi = {
  // source "model": Muxxy's cost is its AI calls alone, and the days run to the day asked for.
  // What a span of days cost is added up when it is asked for, and no event changes days gone by.
  costsHarnesses: (span: { from: string; to: string; source?: "model" }) => read<HarnessCompare>("/v1/costs/harnesses" + query(span), { on: [] }),
  costsScale: () =>
    read<Scale>("/v1/costs/scale", { on: ["config"], every: { ms: 60_000, why: "so a deploy's progress shows as it adds and removes servers" } }),
  // What fills the VM now, apart from the rest of the page: every task that starts, waits or ends changes it, and the
  // rest is slow to work out. A drain's start and end are a change of config.
  costsScaleNow: () => read<VmNow>("/v1/costs/scale/now", { on: ["task", "config"], every: SANDBOXES_PACE }),
  // Its rows are keyed by run and two may hold one task, so it names no `rows`: each change reads it again.
  costsScaleServers: () => read<TaskServers>("/v1/costs/scale/servers", { on: ["task", "config"], every: SANDBOXES_PACE }),
  // Adds, removes or keeps a server, starts the deploy for what is asked for, or sets or raises the limit on their cost. What
  // shows it is read again at the answer: Scale and cost, and the needs.
  scaleServers: (asked: ServersAsked) =>
    send<ServersChanged>("/v1/costs/scale/servers", { method: "POST", body: JSON.stringify(asked) }, { changes: [{ kinds: ["config", "needs"] }] }),
  // A page of log entries: the newest, or with `page` the next older ones, read with the `start` the first page
  // answered and the same filters. `next` is the token for the next older page, null when none is left.
  // With the unit model-calls, `user` (an email) and `repo` keep only the model calls made for that user and in that repo.
  logs: (params: { unit?: string; severity?: string; minutes?: number; q?: string; start?: string; end?: string; page?: string; user?: string; repo?: string }) =>
    // The person pages and refreshes the log themselves: no event names a log line.
    read<LogPage>("/v1/admin/logs" + query(params), { on: [] }),
  // The newest page from `start`, read on a pace while the person follows the log, in view or not.
  logsFollowed: (params: { unit?: string; severity?: string; q?: string; start: string; end?: string; user?: string; repo?: string }) =>
    read<LogPage>("/v1/admin/logs" + query(params), { on: [], every: { ms: 5000, why: "no event names a log line, and Follow shows each as it is logged" }, always: true }),
  deploys: () => read<{ version: string; commit: string | null; revision: string | null }>("/v1/admin/deploys", { on: [] }),
  // Where the deployment runs, for the Google Cloud page's links. servers: those that hold only task sandboxes, each
  // with its name in Google Cloud and the one people read.
  cloud: () => read<{ project: string | null; region: string | null; zone: string | null; servers?: { name: string; said: string }[] }>("/v1/admin/cloud", { on: [] }),
  // The console's users: list them, invite one, set a role, end one's access.
  users: () => read<ConsoleUser[]>("/v1/admin/users", { on: ["users"] }, (r: unknown) => listed<ConsoleUser>(r, "users")),
  // The email domains a user may be invited from: read them, or replace them (at least one). The send answers them
  // as they now stand, which the page shows at once.
  inviteDomains: () => read<string[]>("/v1/admin/invite-domains", { on: ["users"] }, (r: unknown) => listed(r, "domains")),
  setInviteDomains: (domains: string[]) =>
    send(
      "/v1/admin/invite-domains",
      { method: "PUT", body: JSON.stringify({ domains }) },
      { changes: [{ kinds: ["users"] }], shows: shows(adminApi.inviteDomains(), (saved: string[]) => saved) },
      (r: { domains: string[] }) => r.domains,
    ),
  inviteUser: (email: string, role: string) => send<ConsoleUser>("/v1/admin/users", { method: "POST", body: JSON.stringify({ email, role }) }, { changes: [{ kinds: ["users"] }] }),
  setUserRole: (email: string, role: string) =>
    send<ConsoleUser>(`/v1/admin/users/${encodeURIComponent(email)}`, { method: "PATCH", body: JSON.stringify({ role }) }, { changes: [{ kinds: ["users"] }] }),
  deprovisionUser: (email: string) => send<ConsoleUser>(`/v1/admin/users/${encodeURIComponent(email)}`, { method: "DELETE" }, { changes: [{ kinds: ["users", "needs"] }] }),
  // Records that the invite email was copied and a draft opened. Each press sets the time again. It ends the person's
  // send_invite need.
  markInviteSent: (email: string) => send<ConsoleUser>(`/v1/admin/users/${encodeURIComponent(email)}/invite-sent`, { method: "POST" }, { changes: [{ kinds: ["users", "needs"] }] }),
  trustRecord,
  // No entry made before now counts toward their score, so their level is New.
  trustStartOver: (email: string) => send<TrustRecordAnswer>(...changesTrust(email, "start-over", "POST")),
  // Marks a merged change of theirs as reverted, by its task, or takes the mark off again.
  trustMarkReverted: (email: string, taskId: string) => send<TrustRecordAnswer>(...changesTrust(email, `reverts/${encodeURIComponent(taskId)}`, "POST")),
  trustRemoveMark: (email: string, taskId: string) => send<TrustRecordAnswer>(...changesTrust(email, `reverts/${encodeURIComponent(taskId)}`, "DELETE")),
  // How much each user uses Muxxy, for the sysadmin.
  userStats: () => read<UserStatsAnswer>("/v1/sysadmin/users", { on: ["users", "account", "goal", "task", "spend"] }),
  // How each user's use of Muxxy goes over time, dated in the viewer's zone.
  userActivity: () =>
    read<UserActivityAnswer>("/v1/sysadmin/users/activity" + query({ tz: viewerZone() }), { on: ["users", "goal", "task", "spend", "user_activity"] }, (found: UserActivityAnswer) => {
      // During a deploy, a planner from before this read answers with something else: a failed read, not a chart of nothing.
      if (!Array.isArray(found?.users) || !Array.isArray(found?.buckets) || !Array.isArray(found?.figures)) throw new ApiError(502, "Muxxy is being updated");
      return found;
    }),
  // The invite email's words, and saving or resetting them.
  // Each send answers the words as they now stand, which the page shows at once.
  inviteEmail: () => read<InviteWords>("/v1/admin/invite-email", { on: ["users"] }),
  saveInviteEmail: (subject: string, body: string) =>
    send<InviteWords>("/v1/admin/invite-email", { method: "PUT", body: JSON.stringify({ subject, body }) }, { changes: [{ kinds: ["users"] }], shows: shows(adminApi.inviteEmail(), (words: InviteWords) => words) }),
  resetInviteEmail: () =>
    send<InviteWords>("/v1/admin/invite-email", { method: "DELETE" }, { changes: [{ kinds: ["users"] }], shows: shows(adminApi.inviteEmail(), (words: InviteWords) => words) }),
  // The privacy policy and the terms of service, and saving or resetting one.
  publicPages: () => read<{ pages: PublicPage[]; max_chars: number }>("/v1/admin/pages", { on: ["config"] }),
  // Each send answers the page as it now stands, which the page shows at once.
  savePublicPage: (name: string, body: string) =>
    send<PublicPage>(`/v1/admin/pages/${name}`, { method: "PUT", body: JSON.stringify({ body }) }, { changes: [{ kinds: ["config"] }], shows: shows(adminApi.publicPages(), withPage) }),
  resetPublicPage: (name: string) =>
    send<PublicPage>(`/v1/admin/pages/${name}`, { method: "DELETE" }, { changes: [{ kinds: ["config"] }], shows: shows(adminApi.publicPages(), withPage) }),
  // The page as a visitor would see it, for text not saved yet. It saves nothing and changes nothing, so the edge
  // may send it again after a restart, and no read shows its answer: the editor draws it as the sysadmin types.
  previewPublicPage: (name: string, body: string) =>
    send<{ html: string }>(`/v1/admin/pages/${name}/preview`, { method: "POST", body: JSON.stringify({ body }), headers: SAVES_NOTHING }, {}),
  // The page says how issues are filed and why System health is off, which a save of its settings changes.
  health: () => read<HealthList>("/v1/sysadmin/health", { on: ["health", "config"], every: HEALTH_PACE }),
  // What is wrong with Muxxy and how far its fix is, for someone who does not read the problems.
  healthBrief: () =>
    read<HealthBrief>("/v1/sysadmin/health-brief", {
      on: ["health"],
      every: { ms: 60_000, why: "a problem's change is told only to those who read the problems" },
    }),
  // How Muxxy's own events are doing, for the page's Events part. A check that finds something wrong logs a problem,
  // which is a change of health.
  healthEvents: () =>
    read<HealthEvents>("/v1/sysadmin/health/events", {
      on: ["health"],
      every: { ms: 60_000, why: "a check that finds nothing wrong, and a pass that ran, record no event a page reads" },
    }),
  // Which of the week's defects these lines for a high defect would make high, saving nothing.
  healthPreview: (lines: { per_day: number; spread: number; hours: number }) =>
    read<{ high: { signature: string; service: string; says: string; high_now: boolean }[]; defects: number; earlier?: number }>(
      `/v1/sysadmin/health-preview?per_day=${lines.per_day}&spread=${lines.spread}&hours=${lines.hours}`,
      { on: ["health"] },
    ),
  // The goal that fixes System health's issues, for New goal's card and the System health tab's Fixing row: its status,
  // level, tasks and spend change with it, and a save of System health's settings moves where the card watches.
  selfHealing: () => read<SelfHealing>("/v1/sysadmin/self-healing", { on: ["goal", "task", "spend", "config"] }),
  // Who System health's issues go to: the account picked, or the sysadmin's own, matched by email.
  healthAssignee: () => read<{ account: string; matched: boolean }>("/v1/sysadmin/health-assignee", { on: ["config"] }),
  // A change to a problem can change what needs the sysadmin, so each send names the needs too.
  dismissProblem: (signature: string, holdFor: string, reason: string, selection?: HealthSelection) =>
    send<{ signature: string; state: string }>(`/v1/sysadmin/health/${encodeURIComponent(signature)}/dismiss`, { method: "POST", body: JSON.stringify({ for: holdFor, reason, selection }) }, { changes: [{ kinds: ["health", "needs"] }] }),
  undismissProblem: (signature: string, selection?: HealthSelection) =>
    send<{ signature: string }>(`/v1/sysadmin/health/${encodeURIComponent(signature)}/undismiss`, { method: "POST", body: selectionBody(selection) }, { changes: [{ kinds: ["health", "needs"] }] }),
  // Files the problem as an issue, or links it to the open issue that already holds its signature. This settles
  // the need that asked for it.
  fileProblem: (signature: string, selection?: HealthSelection) =>
    send<{ signature: string; state: string; ref: string; url: string; linked: boolean }>(`/v1/sysadmin/health/${encodeURIComponent(signature)}/file`, { method: "POST", body: selectionBody(selection) }, { changes: [{ kinds: ["health", "needs"] }] }),
  // Sends a filed problem that waits for a sysadmin to the self-healing goal: its issue gets System health's label,
  // and that goal's ended task on it goes back to work. This settles the need that asked for it. goal_id: the goal
  // that watches the label, empty when none does, so the page opens New goal with the Self-healing system card.
  sendProblem: (signature: string, selection?: HealthSelection) =>
    send<{ signature: string; state: string; goal_id: string; retried: string[] }>(`/v1/sysadmin/health/${encodeURIComponent(signature)}/send`, { method: "POST", body: selectionBody(selection) }, { changes: [{ kinds: ["health", "task", "needs"] }] }),
  // kind null gives the problem's kind back to the rules.
  setProblemKind: (signature: string, kind: string | null, selection?: HealthSelection) =>
    send<{ signature: string; kind: string }>(`/v1/sysadmin/health/${encodeURIComponent(signature)}/kind`, { method: "PUT", body: JSON.stringify({ kind, selection }) }, { changes: [{ kinds: ["health", "needs"] }] }),
  reviewers: (days: number) => read<{ since: string; until: string; reviewers: ReviewerRow[] }>("/v1/reviewers" + query({ days }), { on: ["task"] }),
  // The names of the checks on the newest commit of a repo's default branch: what its deploy check is picked from.
  repoChecks: (repo: string) => read<{ repo: string; checks: string[] }>(`/v1/repos/${repo}/checks`, { on: ["repo"] }),
  reposAvailable: () => read<{ repos: { name: string; private: boolean }[]; install_urls: string[] }>("/v1/repos/available", { on: ["account", "repo"] }),
};
