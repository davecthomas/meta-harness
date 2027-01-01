import { query, read } from "../../client";

// A cost time series, from GET /v1/costs: the buckets, one series per value of the dimension grouped by, the
// totals, and the trend the server fitted through them.
export interface Costs {
  from: string;
  to: string;
  // hour: a bucket per hour, for AI costs over 7 days at most; each bucket is then a full time, not a day.
  bucket: "hour" | "day" | "week" | "month";
  group_by: string;
  buckets: string[];
  series: { key: string; usd: number[]; total: number }[];
  totals: number[];
  // The least-squares line through the buckets' totals; null with fewer than two buckets.
  trend: { slope: number; start: number; end: number } | null;
  total: number;
  daily_average: number;
  previous_total: number;
  change_percent: number | null;
  projected_month: number | null;
  // The tasks with costs in view whose pull request merged, and the total divided among them. Null when the tasks'
  // outcomes cannot be read, and per_delivered null when none merged.
  delivered: number | null;
  per_delivered: number | null;
  // The users with AI spend on a goal in the range, their user-days, and the total divided by those days.
  active_users: number;
  user_days: number;
  per_active_user: number | null;
  // How fast each figure moves per bucket at the trend, positive when it rises; null with too little to fit a line.
  rates?: { total: number | null; daily_average: number | null; projected_month: number | null; per_delivered: number | null; per_active_user: number | null };
  top_tasks: { task_id: string; title: string | null; usd: number }[];
  // Names for keys that are ids, such as a goal's title.
  labels: Record<string, string>;
  // Every value a filter may take.
  choices: Record<string, string[]>;
  sources: Record<string, { configured: boolean; harvested_at?: string; error?: string | null; note: string }>;
  // all: an admin's view of every cost. own: the model cost of this user's own work.
  scope: "all" | "own";
  // The changes of the servers in these days, which the chart draws as lines. Absent from a planner before them.
  marks?: SizeMark[];
  // The Day view's line at every hour, for AI costs over a month at most: what the 24 hours up to each hour's end
  // cost, per series in the order of series. Null otherwise, and absent from a server before it.
  hourly?: { hours: string[]; series: { key: string; usd: number[] }[]; totals: number[] } | null;
}

// A change of the servers (costs/machine.py): when it took effect, the main server's machine type and the task sandboxes
// all of them run, the label a chart's line shows ("2 servers, 19 task sandboxes", or "e2-highmem-16, 12 task sandboxes"
// from when there was the main server alone), a short one for a narrow chart ("2 servers"), which a planner from before
// it leaves out, and the change in words for its hover.
export interface SizeMark {
  at: string;
  machine_type: string;
  slots: number | null;
  label: string;
  short?: string;
  change: string;
}

// label: the labels of the issue a task worked on. outcome: what became of its pull request (merged, closed,
// open, or none opened). operator: the user whose work it was, which only an admin may pick.
export type CostFilter = "source" | "kind" | "goal" | "repo" | "model" | "label" | "outcome" | "operator" | "activity";
export type CostQuery = { from: string; to: string; bucket: string; group_by: string } & Partial<Record<CostFilter, string>>;

// An average and a median over `count` things; both null with nothing to count.
export interface Both {
  average: number | null;
  median: number | null;
  count: number;
}

// The key numbers, from GET /v1/performance, for the tasks whose last run finished in the days asked.
// One big Performance figure over time (GET /v1/performance/series): each bucket's value, the range's own, and
// the trend line through the buckets. A bucket with no task has null: a gap in the line.
export interface MetricSeries {
  average?: (number | null)[];
  median?: (number | null)[];
  rate?: (number | null)[];
  count: number[];
  overall: { average?: number | null; median?: number | null; rate?: number | null; count?: number; of?: number };
  trend: { slope: number; intercept: number } | null;
}

export interface PerformanceSeries {
  bucket: "day" | "week";
  buckets: string[];
  metrics: Record<string, MetricSeries>;
}

export interface Performance {
  since: string;
  until: string;
  // The date (YYYY-MM-DD, UTC) of the first record; null with none.
  first_record?: string | null;
  tasks: number;
  merged: number;
  cost_per_task: Both;
  cost_per_pull_request: Both;
  cost_per_goal: Both;
  dollar_hours_per_completed_task: Both;
  // How many tries a merged task took to get to green: its own runs and its fix runs.
  tries_to_green?: Both;
  // The merged tasks that got to green with one run and no fix: how many, of how many, and the share.
  first_try_green?: { rate: number | null; count: number; of: number };
  total_usd: string;
  wasted_usd: string;
  review_loop_usd: string;
  // What the goals' planning tasks cost: in the total and in each goal's cost, and not among the tasks.
  planning_usd?: string;
  hours: number;
  // Where the dollar-hours figure stands among measured harness and model pairs.
  leaderboard?: Board;
  // How fast each big figure moves per day or week, as the asked bucket says: the slope of its chart's trend line,
  // positive when it rises. rank is the places gained toward first on the leaderboard. Null with no trend, such as
  // with tasks on fewer than two days; absent from a server before it.
  rates?: Rates;
}

export interface Rates {
  dollar_hours_per_completed_task: number | null;
  tries_to_green: number | null;
  first_try_green: number | null;
  cost_per_task: number | null;
  cost_per_pull_request: number | null;
  cost_per_goal: number | null;
  rank: number | null;
}

// One place on the board: a measured harness and model, or Muxxy, with its dollar-hours per successful task.
export interface BoardRow {
  rank: number;
  harness: string;
  model: string;
  // The skills the pair ran with: "none", "small" or "heavy". Empty for Muxxy's own row.
  skills?: string;
  value: number;
  muxxy: boolean;
}

// The measured pairs with Muxxy among them, cheapest first. rank is null when Muxxy has no figure to place.
export interface Board {
  metric: string;
  rank: number | null;
  of: number;
  multiple_of_best: number | null;
  // How many tasks Muxxy's figure is over.
  tasks: number;
  rows: BoardRow[];
}

// What each goal's model cost is made of, from GET /v1/costs/goals, most expensive goal first.
export interface GoalCosts {
  from: string;
  to: string;
  // The kinds of cost, in the order to show them.
  kinds: string[];
  goals: { goal_id: string; title: string; status: string; total: number; parts: Record<string, number> }[];
}

// The performance feature's calls; src/api.ts spreads them into `api`.
export const performanceApi = {
  // bucket: whether each figure's rate is per day or per week (bucketFor in MetricChart.tsx).
  performance: (span: { from: string; to: string; bucket: "day" | "week" }) => read<Performance>("/v1/performance" + query(span), { on: ["task", "spend"] }),
  performanceSeries: (span: { from: string; to: string; bucket: "day" | "week" }) =>
    read<PerformanceSeries>("/v1/performance/series" + query(span), { on: ["task", "spend"] }),
  goalCosts: (span: { from: string; to: string }) => read<GoalCosts>("/v1/costs/goals" + query(span), { on: ["spend"] }),
  costs: (params: CostQuery) => read<Costs>("/v1/costs" + query(params), { on: ["spend"] }),
};
