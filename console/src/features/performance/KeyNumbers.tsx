import { useState, type ReactNode } from "react";
import { Card, Group, SimpleGrid, Text, Tooltip } from "@mantine/core";
import { api } from "../../api";
import { ErrorAlert } from "../../components/ui";
import { pressKeys } from "../../components/press";
import { dollarHours, usd } from "../../money";
import type { Both } from "./api";
import { BoardChart, RankCard } from "./Leaderboard";
import { MetricDialog, type ChartedFigure } from "./MetricChart";
import { useData } from "../../data";

// The Performance page's key numbers, large: what a task, a pull request and a goal cost, and the dollar-hours a
// successfully completed task takes, each as an average and a median, for the tasks whose last run finished in
// the days in view (GET /v1/performance). Dollar-hours is the one that says which harness, model and thinking
// level to run each kind of task on: dollars times hours for every attempt, over the share of checks that passed.

const DOLLAR_HOURS =
  "Each run's cost in dollars times its length in hours, added up for the tasks shown. Muxxy divides that total by the share of each " +
  "task's checks that passed, counting the repo's checks and the merge. Lower is better, and failed work raises it.";

const NONE: Both = { average: null, median: null, count: 0 };

const dh = (value: number | null): string => (value === null ? "none" : dollarHours(value));

// A big figure. Pressing it opens the figure over the days in view (MetricDialog).
function Big(props: { label: string; both: Both; show: (value: number | null) => string; of: string; help?: string; testid: string; onOpen: () => void }) {
  const label = <Text size="xs" c="dimmed" tt="uppercase" fw={600}>{props.label}</Text>;
  return (
    <FigureCard label={props.label} testid={props.testid} onOpen={props.onOpen}>
      {props.help ? <Tooltip label={props.help} multiline maw={360}>{label}</Tooltip> : label}
      {/* Each number on a line of its own width: side by side in a narrow card, the second was cut off. */}
      <Group gap="lg" mt={6} align="flex-end" wrap="wrap">
        <div style={{ whiteSpace: "nowrap" }}>
          <Text fz={32} fw={700} lh={1.1}>{props.show(props.both.median)}</Text>
          <Text size="xs" c="dimmed">median</Text>
        </div>
        <div style={{ whiteSpace: "nowrap" }}>
          <Text fz={32} fw={700} lh={1.1}>{props.show(props.both.average)}</Text>
          <Text size="xs" c="dimmed">average</Text>
        </div>
      </Group>
      <Text size="xs" c="dimmed" mt={6}>{props.both.count ? `${props.both.count} ${props.of}` : `No ${props.of} in this range`}</Text>
    </FigureCard>
  );
}

const TRIES =
  "How many runs a task took before it merged: its first run plus each fix run. Review runs do not count. " +
  "1 means the first run's pull request merged with no fix.";

// A card that opens its figure's chart: pressed with the pointer, Enter or Space, and said as a button.
function FigureCard(props: { label: string; testid: string; onOpen: () => void; children: ReactNode }) {
  return (
    <Card
      withBorder
      padding="lg"
      data-testid={props.testid}
      role="button"
      tabIndex={0}
      aria-label={`${props.label}: show it over time`}
      onClick={props.onOpen}
      onKeyDown={pressKeys(props.onOpen)}
      className="mh-choice"
      style={{ cursor: "pointer" }}
    >
      {props.children}
    </Card>
  );
}

// from, to: the days in view, the page's own time filter. own: the answer is of the person's own goals alone (the
// costs answer's scope), so the words say the figures are theirs. GET /v1/performance decides which tasks count.
export function KeyNumbers({ from, to, own = false }: { from: string; to: string; own?: boolean }) {
  const { data: found, error } = useData(api.performance({ from, to }), { keep: true });
  const money = (value: number | null) => (value === null ? "none" : usd(value));
  const tries = (value: number | null) => (value === null ? "none" : value.toFixed(value % 1 ? 1 : 0));
  const first = found?.first_try_green;
  const [open, setOpen] = useState<ChartedFigure | null>(null);
  const FIGURES: Record<string, ChartedFigure> = {
    dollar_hours_per_completed_task: { metric: "dollar_hours_per_completed_task", label: "Dollar-hours per successful task", show: dh },
    tries_to_green: { metric: "tries_to_green", label: "Tries until merged", show: tries },
    first_try_green: { metric: "first_try_green", label: "Merged on the first try", show: (v) => (v === null ? "none" : `${Math.round(v * 100)}%`) },
    cost_per_task: { metric: "cost_per_task", label: "Cost per task", show: money },
    cost_per_pull_request: { metric: "cost_per_pull_request", label: "Cost per pull request", show: money },
    cost_per_goal: { metric: "cost_per_goal", label: "Cost per goal", show: money },
  };
  if (error) return <ErrorAlert error={error} />;
  if (!found) return null;
  return (
    <>
      {/* Seven numbers: four and three across on a wide page, so none sits alone on a row. */}
      <SimpleGrid cols={{ base: 1, sm: 2, lg: 4 }} mb="xs" data-testid="key-numbers">
        <Big testid="dollar-hours" label="Dollar-hours per successful task" both={found.dollar_hours_per_completed_task} show={dh} of="merged tasks" help={DOLLAR_HOURS} onOpen={() => setOpen(FIGURES.dollar_hours_per_completed_task)} />
        {found.leaderboard && <RankCard board={found.leaderboard} own={own} />}
        <Big testid="tries-to-green" label="Tries until merged" both={found.tries_to_green ?? NONE} show={tries} of="merged tasks" help={TRIES} onOpen={() => setOpen(FIGURES.tries_to_green)} />
        <FigureCard label="Merged on the first try" testid="first-try-green" onOpen={() => setOpen(FIGURES.first_try_green)}>
          <Tooltip label="The share of merged tasks whose first run's pull request merged with no fix run." multiline maw={360}>
            <Text size="xs" c="dimmed" tt="uppercase" fw={600}>Merged on the first try</Text>
          </Tooltip>
          <Text fz={32} fw={700} lh={1.1} mt={6}>{first?.rate == null ? "none" : `${Math.round(first.rate * 100)}%`}</Text>
          <Text size="xs" c="dimmed" mt={6}>{first?.of ? `${first.count} of ${first.of} merged tasks` : "No merged tasks in this range"}</Text>
        </FigureCard>
        <Big testid="cost-per-task" label="Cost per task" both={found.cost_per_task} show={money} of="tasks" onOpen={() => setOpen(FIGURES.cost_per_task)} />
        <Big testid="cost-per-pr" label="Cost per pull request" both={found.cost_per_pull_request} show={money} of="pull requests" onOpen={() => setOpen(FIGURES.cost_per_pull_request)} />
        <Big testid="cost-per-goal" label="Cost per goal" both={found.cost_per_goal} show={money} of="goals" onOpen={() => setOpen(FIGURES.cost_per_goal)} />
      </SimpleGrid>
      {found.leaderboard && <BoardChart board={found.leaderboard} own={own} />}
      {/* A deploy's test tasks belong to no goal, so they are never among a person's own. */}
      <Text size="sm" c="dimmed" mb="lg" data-testid="key-numbers-note">
        {found.tasks} tasks{own ? " of your goals" : ""} finished in this range, {found.merged} merged. {usd(Number(found.total_usd))} spent:{" "}
        {usd(Number(found.review_loop_usd))} in review and fix runs, {usd(Number(found.planning_usd ?? 0))} on planning, and {usd(Number(found.wasted_usd))} on
        tasks that did not merge.{own ? "" : " These numbers leave out the test tasks a deploy runs."}
      </Text>
      {open && <MetricDialog figure={open} from={from} to={to} onClose={() => setOpen(null)} />}
    </>
  );
}
