// The Advanced tab's settings, in sections, as the service declares them (config/advanced.py SETTINGS): each one's
// key, its field's name, what its info tip says, and its type. Their defaults and ranges come from the service
// (GET /v1/config), so no number is written here. tests/config/test_advanced.py fails when a key, a name or a
// section differs from the service's. Each setting is one line that starts with its key and name, which that test
// reads.

export type AdvancedType =
  | "amount"
  | "whole_dollars"
  | "whole_number"
  | "days"
  | "percent"
  | "seconds"
  | "switch"
  | "text"
  | "label"
  | "sizes"
  | "readers"
  | "choice";

export interface AdvancedSetting {
  key: string;
  // The field's name, which every message that names the setting uses too.
  label: string;
  // What the info tip beside the name says: what the setting does. The view adds the range the service serves.
  tip: string;
  type: AdvancedType;
  // For a size setting: the type of each size's value.
  each?: AdvancedType;
  // What follows a number: a rate, such as "per task", or a unit, such as "GB", which the range's ends take too.
  per?: string;
  // For a number that takes 0 below its range: what 0 does, said in the range ("0, which stops every watch, or ...").
  zero?: string;
  // For a choice: what one value is, which a name off the list is said to be no such of ("time zone").
  what?: string;
  // For a choice: whose list it is, such as "Machine prices". Muxxy's own when left out.
  where?: string;
  // For a choice with no default: what its empty field reads, since Muxxy then works the value out.
  empty?: string;
  // How a refused save starts a reason about this setting that does not name its key (advanced.py PICK_FLOOR).
  refused?: string;
}

export interface AdvancedSection {
  key: string;
  title: string;
  settings: AdvancedSetting[];
}

// What a task sandbox is: the info beside each number of them, on Scale and cost, User statistics, Task policy and here.
export const TASK_SANDBOX_INFO = "A task sandbox is where Muxxy works on one task. More task sandboxes mean more tasks worked on at the same time.";

export const ADVANCED_SECTIONS: AdvancedSection[] = [
  {
    key: "spending", title: "Spending",
    settings: [
      { key: "max_usd_by_size", label: "Task spend limit by size", type: "sizes", each: "amount", per: "per task", tip: "What a task of each size may spend, unless its issue names a spend limit. A size left empty takes Task spend limit with no size. None may pass the most one task may spend, on Task policy." },
      { key: "default_task_usd", label: "Task spend limit with no size", type: "amount", per: "per task", tip: "What a task may spend when neither its issue nor its size sets a limit. Muxxy holds it to the most one task may spend." },
      { key: "model_calls_day_usd", label: "Cap on Muxxy's model calls in 24 hours", type: "whole_dollars", tip: "The most all of Muxxy's own model calls may cost together in 24 hours, whoever pays. At the cap, Muxxy makes no more until older calls are 24 hours old." },
      { key: "narratives_max_usd", label: "Daily cap on narratives and What's left suggestions", type: "amount", per: "per day", tip: "The most narratives and the suggestions in What's left may cost together in a day." },
      { key: "overview_max_usd", label: "Daily cap on each person's Overview", type: "amount", per: "per day", tip: "The most one person's Overview reports and answers may cost in a day." },
      { key: "writing_pass_day_usd", label: "Daily cap on the writing pass", type: "amount", per: "per day", tip: "The most the writing pass may cost in a day. The writing pass checks text before Muxxy posts it, and rewrites text that fails." },
      { key: "review_max_usd", label: "Spend limit of one review, of a plan or a document", type: "amount", per: "per review", tip: "The most one review of a plan or a document may spend. Left empty, it takes the planner's spend limit for the goal's owner." },
      { key: "default_overage_percent", label: "Default overage for a new goal", type: "percent", tip: "How far past its budget a new goal may go before it stops, as a percent of the budget. Each goal can change its own." },
    ],
  },
  {
    key: "planning", title: "Planning",
    settings: [
      { key: "max_split_parts", label: "Most tasks from one issue", type: "whole_number", tip: "How many tasks the planner may split one issue into." },
      { key: "max_new_tasks", label: "Most new tasks in one plan", type: "whole_number", tip: "How many new tasks one plan may hold. Muxxy plans the rest of a goal when those have ended." },
      { key: "plan_review_rounds", label: "Plan reviews Muxxy starts itself", type: "whole_number", tip: "How many reviews of a plan Muxxy starts on its own. A person's edit starts the count again." },
      { key: "document_review_rounds", label: "Document reviews Muxxy starts itself", type: "whole_number", tip: "How many reviews of a document Muxxy starts on its own. A person's Review again starts the count again." },
      { key: "narratives_enabled", label: "Narratives and What's left suggestions", type: "switch", tip: "Whether Muxxy writes narratives and the suggestions in What's left." },
      { key: "narrative_readers", label: "Narrative readers", type: "readers", tip: "The readers a narrative can be written for. Each has a label, which people pick above the narrative, and text that tells Muxxy who reads it." },
    ],
  },
  {
    key: "runs", title: "Tasks and runs",
    settings: [
      { key: "max_turns_by_size", label: "Turns per task by size", type: "sizes", each: "whole_number", per: "turns", tip: "How many turns a task of each size may take across its runs. Past it, the Task Manager stops sending the task back." },
      { key: "step_up_turns", label: "Turns before a stronger model takes over", type: "whole_number", per: "turns", tip: "A coding run still going after this many turns stops, and the next tier's model goes on from its work. 0 turns this off." },
      { key: "disk_per_run_gb", label: "Disk per run", type: "whole_number", per: "GB", tip: "How much disk one run may use. A run that uses more stops, and its task fails." },
      { key: "closed_run_days", label: "Days Muxxy keeps a closed run's folder", type: "days", tip: "How long Muxxy keeps the run folder of a closed or canceled task after its last change. Then Muxxy deletes it." },
      { key: "failed_run_days", label: "Days Muxxy keeps a failed run's folder", type: "days", tip: "How long Muxxy keeps the run folder of a failed task after its last change. A retry in that time goes on from the work it kept." },
      { key: "egress_check_run_days", label: "Days Muxxy keeps a failed egress check's folder", type: "days", tip: "How long Muxxy keeps an egress check's folder after its last change." },
      { key: "sandbox_services", label: "Database beside every run", type: "switch", tip: "Whether each run gets a database of its own beside it." },
      { key: "autoscale_minutes", label: "Minutes work must want a task sandbox to count", type: "whole_number", per: "minutes", tip: "How many minutes in a row work must want a number of task sandboxes before Muxxy counts it toward the server's size. Scale and cost shows the size that gives." },
      { key: "autoscale_repeat_days", label: "Days a level must be reached", type: "whole_number", per: "days", tip: "On how many days work must want that many task sandboxes. Two days next to each other count once. At 1, one busy day is enough." },
      { key: "autoscale_days", label: "Days of demand Muxxy reads", type: "days", tip: "How many days back Muxxy reads, today included. It picks a smaller size only when it has a record of each of them." },
      { key: "autoscale_spare_percent", label: "Spare room on the server", type: "percent", tip: "How much room Muxxy adds to what the work wanted when it sizes the server, rounded up to a whole task sandbox. At 15%, work that wanted 11 task sandboxes gets a server that can run at least 13." },
      { key: "autoscale", label: "Auto-scaling", type: "switch", tip: "Whether Muxxy moves to a larger or smaller server as its work needs. It moves when no task sandbox is in use, or after 24 hours for a larger server. Muxxy stops for a few minutes while it moves. While this is on, Muxxy may use every task sandbox the server can run." },
      { key: "added_servers_month_usd", label: "Most to spend on added servers per month", type: "whole_dollars", per: "per month", tip: "The most the servers Muxxy adds for task sandboxes may cost together, at the prices in Machine prices. Muxxy adds no server past it. When it is less than they cost now, Muxxy removes servers until the rest fit." },
      { key: "autoscale_ceiling", label: "Most task sandboxes at once", type: "choice", what: "size", where: "Machine prices", empty: "Automatic", tip: `${TASK_SANDBOX_INFO} This is the largest server auto-scaling may move to, from Machine prices. With none set, it is the largest one there.` },
      { key: "autoscale_floor", label: "Fewest task sandboxes at once", type: "choice", what: "size", where: "Machine prices", empty: "Automatic", refused: "Fewest task sandboxes at once", tip: `${TASK_SANDBOX_INFO} This is the smallest server auto-scaling may move to, from Machine prices. With none set, it is the smallest one there. Set one to keep room for work you know is coming.` },
    ],
  },
  {
    key: "pull_requests", title: "Pull requests and files",
    settings: [
      { key: "merge_wait_minutes", label: "Repair the default branch", type: "whole_number", tip: "Whether Muxxy repairs a default branch whose GitHub checks fail. Merges don't wait either way." },
      { key: "file_headers", label: "File headers", type: "switch", tip: "Whether Muxxy puts a comment at the top of each file a run creates, saying which run made it. A repo or a goal can set its own." },
      { key: "file_header_text", label: "File header text", type: "text", tip: "The words of that comment. Muxxy fills in $run_id, $task_id, $goal_id, $candidate and $repo." },
      { key: "security_alert_label", label: "Theme label of a security alert", type: "label", tip: "The label Muxxy gives each issue it files for a security alert, in any repo. None files them without one." },
    ],
  },
  {
    key: "timing", title: "Timing",
    settings: [
      { key: "label_watch_seconds", label: "How often label-watching goals look for new issues", type: "seconds", zero: "stops every watch", tip: "How long goals that watch a label wait between looks for new issues." },
      { key: "updates_min_seconds", label: "Least time between two planner updates on a goal", type: "seconds", tip: "The shortest time between two updates the planner writes on one goal." },
      { key: "overview_min_seconds", label: "Least time between two Overview reports", type: "seconds", tip: "The shortest time between two Overview reports for one person." },
    ],
  },
  {
    key: "display", title: "Numbers and dates",
    settings: [
      { key: "locale", label: "Number and date format", type: "choice", what: "locale", tip: "How Muxxy writes numbers, money and dates, by language and region. en-US writes $1,234.50 and Dec 18, 2026. de-DE writes 1.234,50 $ and 18.12.2026. Amounts stay in US dollars." },
      { key: "time_zone", label: "Time zone", type: "choice", what: "time zone", tip: "The time zone of the dates and times Muxxy writes in issues, pull requests and messages. The console shows each person their own time zone." },
    ],
  },
];

// The sizes of an issue, as the service serves them with a size setting; these when it serves none.
export const ISSUE_SIZES = ["small", "medium", "large"];

// Where `/config?kind=advanced&field=<key>` lands: the setting's row.
export function advancedRowId(key: string): string {
  return `advanced-${key}`;
}

// How the hint beside a name the list lacks ends, when an empty field says more than that the default applies:
// "leave it empty for automatic".
export const emptiedHint = (setting: AdvancedSetting): string | undefined => setting.empty && ` for ${setting.empty.toLowerCase()}`;

// One setting, by its key, for a page that shows its field away from the Advanced tab.
export function advancedSetting(key: string): AdvancedSetting {
  const found = ADVANCED_SECTIONS.flatMap((section) => section.settings).find((setting) => setting.key === key);
  if (!found) throw new Error(`The Advanced tab has no setting ${key}.`);
  return found;
}
