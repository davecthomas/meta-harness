import { useState } from "react";
import { SimpleGrid, Text } from "@mantine/core";
import { api } from "../../api";
import { ErrorAlert } from "../../components/ui";
import { StatTile, type Heading } from "../../components/StatTile";
import { dollarHours, money, number, share } from "../../display";
import type { Both, Rates } from "./api";
import { BoardChart, RankCard } from "./Leaderboard";
import { MetricDialog, bucketFor, rateInfo, type ChartedFigure } from "./MetricChart";
import { useData } from "../../data";

// The Performance page's key numbers: what a task, a pull request and a goal cost, and the dollar-hours a successfully
// completed task takes, each as a median and an average, for the tasks whose last run finished in the days in view
// (GET /v1/performance). Dollar-hours is the one that says which harness, model and thinking level to run each kind of
// task on: dollars times hours for every attempt, over the share of checks that passed. Each is a StatTile with the
// rate its chart's trend line moves at, per day or per week as the chart counts (bucketFor).

const NONE: Both = { average: null, median: null, count: 0 };

// How each number is worked out, for its "i".
const INFO = {
  dollar_hours_per_completed_task:
    "For each run, Muxxy multiplies its cost in dollars by its length in hours. The average adds these up for all tasks, then divides by how many tasks succeeded. " +
    "A task counts as one success when its checks passed and it merged, and as half when only one of those is true. The median is the merged task in the middle. Lower is better.",
  tries_to_green:
    "Muxxy counts the runs each merged task took: its first run plus each fix run. Review runs do not count. The average is all those runs divided by the number of merged tasks. " +
    "The median is the task in the middle. 1 means a task merged with no fix.",
  first_try_green: "Muxxy counts the merged tasks that needed no fix run, then divides by all merged tasks. Higher is better.",
  cost_per_task:
    "Muxxy adds up what each task's runs cost: coding, fixes and reviews. It counts each task whose last run finished in these days, merged or not. " +
    "The average is the total divided by the number of tasks. The median is the task in the middle.",
  cost_per_pull_request:
    "Muxxy adds up what each task's runs cost, for tasks that opened a pull request. The average is the total divided by the number of those tasks. The median is the task in the middle.",
  cost_per_goal:
    "Muxxy adds up what each goal's tasks cost, with planning. It counts the tasks whose last run finished in these days. " +
    "The average is the total divided by the number of goals. The median is the goal in the middle.",
};

const dh = (value: number | null): string => (value === null ? "none" : dollarHours(value));
const cost = (value: number | null) => (value === null ? "none" : money(value));
const tries = (value: number | null) => (value === null ? "none" : number(value, value % 1 ? 1 : 0));
const firstTry = (value: number | null) => (value === null ? "none" : share(value));

type Metric = Exclude<keyof Rates, "rank">;

// Each big number with a median and an average: its label, how a value reads, what its count counts, and how its rate
// reads and which way is good. A cost is better falling, so each is.
const BOTH: { metric: Exclude<Metric, "first_try_green">; testid: string; label: string; show: (value: number | null) => string; of: string; speed?: (speed: number) => string }[] = [
  { metric: "dollar_hours_per_completed_task", testid: "dollar-hours", label: "Dollar-hours per successful task", show: dh, of: "merged tasks", speed: (v) => number(v, 3) },
  { metric: "tries_to_green", testid: "tries-to-green", label: "Tries until merged", show: tries, of: "merged tasks", speed: (v) => number(v, 2) },
  { metric: "cost_per_task", testid: "cost-per-task", label: "Cost per task", show: cost, of: "tasks" },
  { metric: "cost_per_pull_request", testid: "cost-per-pr", label: "Cost per pull request", show: cost, of: "pull requests" },
  { metric: "cost_per_goal", testid: "cost-per-goal", label: "Cost per goal", show: cost, of: "goals" },
];

// from, to: the days in view, the page's own time filter. own: the answer is of the person's own goals alone (the
// costs answer's scope), so the words say the figures are theirs. GET /v1/performance decides which tasks count.
export function KeyNumbers({ from, to, own = false }: { from: string; to: string; own?: boolean }) {
  const bucket = bucketFor(from, to);
  const { data: found, error } = useData(api.performance({ from, to, bucket }), { keep: true });
  const [open, setOpen] = useState<ChartedFigure | null>(null);
  if (error) return <ErrorAlert error={error} />;
  if (!found) return null;
  // With no rates, as from a server before them, each number shows with no rate.
  const rate = (metric: keyof Rates, rest: Omit<Heading, "value" | "per"> = {}): Heading => ({ value: found.rates?.[metric], per: bucket, ...rest });
  const tile = (row: (typeof BOTH)[number]) => {
    const both = found[row.metric] ?? NONE;
    return (
      <StatTile
        key={row.metric}
        data-testid={row.testid}
        label={row.label}
        values={[{ value: row.show(both.median), caption: "median" }, { value: row.show(both.average), caption: "average" }]}
        rate={rate(row.metric, row.speed ? { show: row.speed } : {})}
        note={both.count ? `${number(both.count)} ${row.of}` : `No ${row.of} in this range`}
        info={`${INFO[row.metric]} ${rateInfo(bucket)}`}
        onClick={() => setOpen({ metric: row.metric, label: row.label, show: row.show })}
        action="show it over time"
      />
    );
  };
  const first = found.first_try_green;
  const [dollars, triesRow, ...costs] = BOTH;
  return (
    <>
      {/* Seven numbers: four and three across on a wide page, so none sits alone on a row. */}
      <SimpleGrid cols={{ base: 1, sm: 2, lg: 4 }} mb="xs" data-testid="key-numbers">
        {tile(dollars)}
        {found.leaderboard && <RankCard board={found.leaderboard} own={own} rate={rate("rank")} />}
        {tile(triesRow)}
        <StatTile
          data-testid="first-try-green"
          label="Merged on the first try"
          value={firstTry(first?.rate ?? null)}
          rate={rate("first_try_green", { show: share, good: "up" })}
          note={first?.of ? `${number(first.count)} of ${number(first.of)} merged tasks` : "No merged tasks in this range"}
          info={`${INFO.first_try_green} ${rateInfo(bucket, "share")}`}
          onClick={() => setOpen({ metric: "first_try_green", label: "Merged on the first try", show: firstTry })}
          action="show it over time"
        />
        {costs.map(tile)}
      </SimpleGrid>
      {found.leaderboard && <BoardChart board={found.leaderboard} own={own} />}
      {/* A deploy's test tasks belong to no goal, so they are never among a person's own. */}
      <Text size="sm" c="dimmed" mb="lg" data-testid="key-numbers-note">
        {found.tasks} tasks{own ? " of your goals" : ""} finished in this range, {found.merged} merged. {money(Number(found.total_usd))} spent:{" "}
        {money(Number(found.review_loop_usd))} in review and fix runs, {money(Number(found.planning_usd ?? 0))} on planning, and {money(Number(found.wasted_usd))} on
        tasks that did not merge.{own ? "" : " These numbers leave out the test tasks a deploy runs."}
      </Text>
      {open && <MetricDialog figure={open} from={from} to={to} onClose={() => setOpen(null)} />}
    </>
  );
}
