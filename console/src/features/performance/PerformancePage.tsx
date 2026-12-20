import { OpenHealthButton } from "../admin/OpenHealthButton";
import { CostUser, whose } from "../admin/CostUser";
import { adminApi } from "../admin/api";
import { useData } from "../../data";
import { useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { Alert, Anchor, Button, Center, Group, Loader, MultiSelect, NativeSelect, Paper, SegmentedControl, SimpleGrid, Stack, Table, Text, TextInput, UnstyledButton } from "@mantine/core";
import { useMediaQuery } from "@mantine/hooks";
import { IconArrowRight, IconTrendingDown, IconTrendingUp } from "@tabler/icons-react";
import { api, type CostFilter, type Costs } from "../../api";
import { SimilarShown } from "./SimilarShown";
import { DataTable, Empty, ErrorAlert, FoldSection, PageHeader, when, usePageTitle } from "../../components/ui";
import { GoalCosts } from "./GoalCosts";
import { useOutside } from "../../components/Outside";
import { SideScroll } from "../../components/SideScroll";
import { Refreshing } from "../../components/Refreshing";
import { Said } from "../../components/Said";
import { KeyNumbers } from "./KeyNumbers";
import { RecordsStart } from "./RecordsStart";
import { CostChart, seriesColor } from "./CostChart";
import { withoutSeries } from "./hideSeries";
import { usd } from "../../money";
import { StatGrid, StatTile } from "../../components/StatTile";

// Performance: what Muxxy costs over time, where the money goes, and where it is heading. An admin
// sees every cost source; anyone else, the model cost of their own work, and the page says which it is showing.
// The range, bucket, breakdown and filters live in the URL, so a view can be shared.

const EMPTY_KEY = "-";
const DEFAULT_RANGE = "7";

const RANGES = [
  { value: "7", label: "7 days" },
  { value: "30", label: "30 days" },
  { value: "90", label: "90 days" },
  { value: "custom", label: "Custom" },
];
const BUCKETS = [{ value: "hour", label: "Hourly" }, { value: "day", label: "Daily" }, { value: "week", label: "Weekly" }, { value: "month", label: "Monthly" }];
// The Hour view's longest range: AI costs have hours, the cloud bill only days (HOUR_VIEW_DAYS in costs/api.py).
const HOUR_VIEW_DAYS = 7;
// Cost category first: AI (what model calls cost) or cloud (the Google Cloud bill), or both. Each category
// has its own breakdowns and filters, since a model, a goal or a kind of run means nothing for the cloud bill,
// and a billed service nothing for model calls. Each category's costs are the source of that name.
export type Category = "all" | "ai" | "cloud";
// Each filter's width: room for its name or a value, so several sit in one row.
const FILTER_WIDTH = 132;
const DEFAULT_CATEGORY: Category = "ai";
const SOURCE_OF: Record<Category, string | null> = { all: null, ai: "model", cloud: "cloud" };
const CATEGORIES: { value: Category; label: string }[] = [
  { value: "all", label: "All" },
  { value: "ai", label: "AI" },
  { value: "cloud", label: "Cloud" },
];
// Within a category, the dimension each breakdown is. In both kinds the source's item is "kind": for AI the
// kind of run, for the cloud bill the service billed.
const BREAKDOWNS: Record<Category, { value: string; label: string; group_by: string }[]> = {
  all: [{ value: "category", label: "Cost category", group_by: "source" }],
  ai: [
    { value: "model", label: "Model", group_by: "model" },
    { value: "run", label: "Run type", group_by: "kind" },
    // The job Muxxy was doing, named as the AI models page names its jobs. A cost from before it was recorded is Other.
    { value: "activity", label: "Activity", group_by: "activity" },
    { value: "goal", label: "Goal", group_by: "goal" },
    { value: "repo", label: "Repository", group_by: "repo" },
    { value: "operator", label: "User", group_by: "operator" },
    // A task whose issue carries several labels counts an even share under each, so the bars still add up.
    { value: "label", label: "Label", group_by: "label" },
    { value: "outcome", label: "Pull request outcome", group_by: "outcome" },
  ],
  cloud: [{ value: "service", label: "Cloud service", group_by: "kind" }],
};
const FILTERS: Record<Category, { name: CostFilter; label: string }[]> = {
  all: [],
  ai: [
    { name: "model", label: "Model" },
    { name: "kind", label: "Run type" },
    { name: "activity", label: "Activity" },
    { name: "goal", label: "Goal" },
    { name: "repo", label: "Repository" },
    { name: "label", label: "Label" },
    { name: "outcome", label: "Pull request" },
    // An admin's only: the costs API lists no other user to anyone else.
    { name: "operator", label: "User" },
  ],
  cloud: [{ name: "kind", label: "Cloud service" }],
};
// Every filter's name, so a change of category clears the ones it leaves behind.
const FILTER_NAMES = [...new Set(Object.values(FILTERS).flat().map((f) => f.name))];
// What became of a task's pull request: what merged work cost, and what abandoned work cost, are one choice each.
export const OUTCOME_NAMES: Record<string, string> = {
  merged: "Merged",
  closed: "Closed without merging",
  open: "Still open",
  none: "No pull request",
};
const NAMES: Record<string, string> = {
  model: "AI",
  cloud: "Cloud",
  task: "Task runs",
  review: "Reviews",
  fix: "Fixes",
  planning: "Planning",
  narratives: "Narratives",
  writing: "Writing pass",
  other: "Other",
  "": "Not attributed",
};

const iso = (day: Date) => day.toISOString().slice(0, 10);

// The first and last day of a range of n days ending today.
export function rangeDays(n: number, today = new Date()): { from: string; to: string } {
  const first = new Date(today);
  first.setUTCDate(first.getUTCDate() - (n - 1));
  return { from: iso(first), to: iso(today) };
}

// What a series or a filter's value is called. category: the cost category in view, since under Cloud a
// "kind" value is a service's own name and is shown as it is.
// How many days the range covers, which the change figure compares against the same number of days before.
export function spanDays(costs: Pick<Costs, "from" | "to">): number {
  return Math.round((Date.parse(costs.to) - Date.parse(costs.from)) / 86_400_000) + 1;
}

export function costLabel(key: string, costs: Pick<Costs, "labels" | "group_by">, category: Category = "all"): string {
  if (costs.labels[key]) return costs.labels[key];
  if (costs.group_by === "outcome" && OUTCOME_NAMES[key]) return OUTCOME_NAMES[key];
  if (costs.group_by === "label" && key === "") return "No label";
  if (costs.group_by === "activity" && key === "") return "Other";
  if (key === "" || key === "other") return NAMES[key];
  // A model named "task" would be a model: only the dimensions with fixed values are renamed.
  if (costs.group_by === "source" || (costs.group_by === "kind" && category !== "cloud")) return NAMES[key] ?? key;
  return key;
}

// Performance: the AI costs of the work, with the key numbers, the goals' costs and the similar goals shown.
// The cloud bill is the deployment's, so it is on the sysadmin's Costs page, with every user's AI cost.
export function PerformancePage() {
  usePageTitle("Performance");
  return (
    <>
      <PageHeader title="Performance" />
      <CostExplorer
        fixed="ai"
        // Everyone, since it explains the figures they see: a regular user's first record is their own.
        beside={(span) => <RecordsStart from={span.from} to={span.to} />}
        // Under the filters, so the time in view is plainly theirs too. Everyone sees them: the two reads hold a
        // regular user to their own goals, and `own` only changes the words.
        between={(span, own) => (
          <>
            <KeyNumbers from={span.from} to={span.to} own={own} />
            <GoalCosts from={span.from} to={span.to} />
          </>
        )}
      />
      <SimilarShown />
    </>
  );
}

// Costs over a range: the range and its filters, the totals, the chart, where the money went, and where the
// figures come from. fixed: which costs, AI or the cloud bill; without it the person picks All, AI or Cloud, and
// the URL keeps the pick (the sysadmin's Costs page). It opens on AI, so its totals compare with what AI costs
// elsewhere until the person adds the cloud bill. between: what goes under the filters, and after: what goes at
// the bottom of the page, each for the range and the category they set. byUser: a picker of the registered users
// beside the category, whose pick narrows every figure to that user's work. The cloud bill belongs to no user, so a
// picked user's costs are AI costs, and the picker stands in for the User filter.
type Slot = (span: { from: string; to: string }, own: boolean, category: Category) => React.ReactNode;
export function CostExplorer({ fixed, between, beside, after, byUser = false }: { fixed?: "ai" | "cloud"; beside?: (span: { from: string; to: string }, own: boolean) => React.ReactNode; between?: Slot; after?: Slot; byUser?: boolean }) {
  const [params, setParams] = useSearchParams();
  // The last 7 days unless the URL names another range: the week is what an owner looks at first.
  const range = params.get("range") ?? DEFAULT_RANGE;
  const asked = params.get("bucket") ?? "day";
  // The picked users, from the URL's comma-separated list; none is all users.
  const users = byUser ? (params.get("user") ?? "").split(",").filter(Boolean) : [];
  const user = users.join(",");
  // Their names, for the chart's title: the list the picker reads, on the sysadmin's page alone.
  const people = useData(byUser ? adminApi.users() : null);
  const category: Category = fixed ?? (user ? "ai" : CATEGORIES.find((c) => c.value === params.get("category"))?.value ?? DEFAULT_CATEGORY);
  // The category's filters, less the User filter where the picker stands in for it.
  const offered = FILTERS[category].filter((f) => !(byUser && f.name === "operator"));
  const breakdowns = BREAKDOWNS[category];
  const breakdown = breakdowns.find((b) => b.value === params.get("by")) ?? breakdowns[0];
  const by = breakdown.value;
  const custom = range === "custom";
  const span = useMemo(
    () =>
      custom
        ? { from: params.get("from") ?? rangeDays(Number(DEFAULT_RANGE)).from, to: params.get("to") ?? rangeDays(Number(DEFAULT_RANGE)).to }
        : rangeDays(Number(range) || Number(DEFAULT_RANGE)),
    [custom, range, params],
  );
  // Only the category's own filters apply: one left in the URL from another category would hide its costs.
  const filters = useMemo(
    () => Object.fromEntries(offered.flatMap((f) => (params.get(f.name) ? [[f.name, params.get(f.name)!]] : []))),
    // offered follows from category and byUser.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [params, category, byUser],
  );
  // Hours only for AI costs over a week at most; a link to the Hour view of more falls back to days.
  const hoursOffered = category === "ai" && (Date.parse(span.to) - Date.parse(span.from)) / 86_400_000 < HOUR_VIEW_DAYS;
  const bucket = asked === "hour" && !hoursOffered ? "day" : asked;
  // Below the sm breakpoint (48em) the filters fold behind a button that says how many are set.
  const phone = useMediaQuery("(max-width: 47.99em)") ?? false;
  const [filtersOpen, setFiltersOpen] = useState(false);
  const source = SOURCE_OF[category];
  // A new range or filter keeps the last answer on screen until its own lands, so the page does not drop to a
  // loader, and `own` stays what the last answer said: the admin's parts below do not mount and read for a moment.
  const { data: costs, error, refreshing } = useData(api.costs({ ...span, bucket, group_by: breakdown.group_by, ...filters, ...(source ? { source } : {}), ...(user ? { operator: user } : {}) }), { keep: true });
  const own = costs?.scope === "own";
  // The series the person hid with their legend chips, from the URL's comma-separated list. They belong to the
  // breakdown in view, so a new breakdown or category clears them.
  // The empty key (Other, No label) is written as "-" in the URL, since an empty entry would not survive the split.
  const hidden = (params.get("hide") ?? "").split(",").filter(Boolean).map((k) => (k === EMPTY_KEY ? "" : k));
  const shownCosts = costs ? withoutSeries(costs, hidden) : costs;
  const toggle = (key: string) => set({ hide: (hidden.includes(key) ? hidden.filter((k) => k !== key) : [...hidden, key]).map((k) => (k === "" ? EMPTY_KEY : k)).join(",") || null });
  // An outside system that is down now: the page says so, since its numbers take in the time it was down.
  const down = useOutside();

  const set = (changes: Record<string, string | null>) => {
    const next = new URLSearchParams(params);
    for (const [key, value] of Object.entries(changes)) {
      if (value) next.set(key, value);
      else next.delete(key);
    }
    setParams(next, { replace: true });
  };

  // A filter with a value always shows, so it can be cleared; one with a single choice has nothing to pick.
  const shown = costs ? offered.filter((f) => filters[f.name] || (costs.choices[f.name]?.length ?? 0) > 1) : [];
  const setCount = Object.keys(filters).length;
  const label = (key: string) => (costs ? costLabel(key, costs, category) : key);
  // A series' color is its place among every value its dimension takes, so filtering never repaints the rest.
  const dimension = breakdown.group_by === "kind" ? "kind" : breakdown.group_by;
  const order = costs ? (costs.choices[dimension]?.length ? costs.choices[dimension] : costs.series.map((s) => s.key).sort()) : [];
  const trend = costs?.trend;
  // The cloud bill that cannot be read: not connected, or every read has failed and nothing was ever read. Under
  // Cloud the page says why in place of the numbers, since $0.00 would say the cloud cost nothing; under All it
  // says why above them, since their totals leave the bill out.
  const cloud = category !== "ai" ? costs?.sources.cloud : undefined;
  const cloudTotal = category === "cloud" ? Number(costs?.total ?? 0) : (costs?.series.find((s) => s.key === "cloud")?.total ?? 0);
  const cloudUnread = cloud && (!cloud.configured ? cloud.note : cloud.error && (!cloud.harvested_at || cloudTotal === 0) ? cloud.error : "") || "";
  const unread = category === "cloud" ? cloudUnread : "";
  const per = bucket === "day" ? "day" : bucket;

  return (
    <>
      <ErrorAlert error={error} />
      {down.length > 0 && (
        <Text size="sm" c="dimmed" mb="md" data-testid="performance-outside">
          {down.map((d) => d.name).join(" and ")} {down.length === 1 ? "is" : "are"} down now. Tasks that failed or waited in that time count in these numbers.
        </Text>
      )}
      {own && (
        <Alert color="blue" mb="md" data-testid="own-scope">
          This page shows the goals you created: what their model calls cost and how their tasks went. An admin sees every goal&apos;s cost.
        </Alert>
      )}
      <Paper p="sm" mb="lg" withBorder>
        <Stack gap="xs">
          <Group gap="xs" align="flex-end" wrap="wrap">
            {!fixed && (
              <SegmentedControl
                size="xs"
                aria-label="Cost category"
                value={category}
                onChange={(v) => set({ category: v === DEFAULT_CATEGORY ? null : v, by: null, hide: null, ...Object.fromEntries(FILTER_NAMES.map((name) => [name, null])) })}
                data={CATEGORIES.map((c) => ({ ...c, disabled: Boolean(user) && c.value !== "ai" }))}
              />
            )}
            {byUser && !own && (
              <CostUser
                value={users}
                width={phone ? "100%" : 220}
                onChange={(emails) => set({ user: emails.join(",") || null, ...(emails.length ? { category: null, operator: null } : {}) })}
              />
            )}
            <SideScroll chosen={range}>
              <SegmentedControl size="xs" aria-label="Range" value={range} onChange={(v) => set({ range: v, ...(v === "custom" ? span : { from: null, to: null }) })} data={RANGES} />
            </SideScroll>
            {beside?.(span, own)}
            {custom && (
              <>
                <TextInput size="xs" type="date" aria-label="From" value={span.from} max={span.to} onChange={(e) => set({ from: e.currentTarget.value })} />
                <TextInput size="xs" type="date" aria-label="To" value={span.to} min={span.from} onChange={(e) => set({ to: e.currentTarget.value })} />
              </>
            )}
            <SegmentedControl size="xs" aria-label="Show costs per hour, day, week or month" value={bucket} onChange={(v) => set({ bucket: v })} data={BUCKETS.map((b) => ({ ...b, disabled: b.value === "hour" && !hoursOffered }))} />
            <Refreshing on={refreshing} />
          </Group>
          {/* Each filter says its name inside its field until a value is picked, so no row of labels takes room. */}
          <Group gap="xs" align="center" wrap="wrap">
            {breakdowns.length > 1 ? (
              <NativeSelect
                size="xs"
                w={phone ? "100%" : FILTER_WIDTH}
                aria-label="Break down by"
                data={breakdowns.map((b) => ({ value: b.value, label: `By ${b.label.toLowerCase()}` }))}
                value={by}
                onChange={(e) => set({ by: e.currentTarget.value, hide: null })}
              />
            ) : (
              <Text size="xs" c="dimmed">By {breakdown.label.toLowerCase()}</Text>
            )}
            {costs && phone && shown.length > 0 && (
              <Button size="xs" variant="default" aria-expanded={filtersOpen} onClick={() => setFiltersOpen((o) => !o)}>
                Filters{setCount > 0 ? ` (${setCount})` : ""}
              </Button>
            )}
            {costs && (!phone || filtersOpen) &&
              shown
                .map((f) => (
                  <MultiSelect
                    key={f.name}
                    size="xs"
                    aria-label={f.label}
                    placeholder={f.label}
                    clearable
                    w={phone ? "100%" : FILTER_WIDTH}
                    data={[...new Set([...(costs.choices[f.name] ?? []), ...(filters[f.name] ?? "").split(",").filter(Boolean)])].map((value) => ({
                      value,
                      label:
                        f.name === "outcome"
                          ? (OUTCOME_NAMES[value] ?? value)
                          : (costs.labels[value] ?? (f.name === "kind" && category !== "cloud" ? (NAMES[value] ?? value) : value)),
                    }))}
                    value={(filters[f.name] ?? "").split(",").filter(Boolean)}
                    onChange={(values) => set({ [f.name]: values.join(",") || null })}
                  />
                ))}
          </Group>
        </Stack>
      </Paper>

      {between?.(span, own, category)}

      {!costs && !error && <Center h={240}><Loader /></Center>}
      {costs && unread && (
        <Alert color="yellow" variant="light" title="The Google Cloud bill cannot be read yet" mb="lg" data-testid="cost-unread">
          <Said raw={unread} />
          <OpenHealthButton mt="xs" />
        </Alert>
      )}
      {costs && !unread && category === "all" && cloudUnread && (
        <Alert color="yellow" variant="light" title="These totals leave out the Google Cloud bill" mb="lg" data-testid="cost-unread">
          <Said raw={cloudUnread} />
          <OpenHealthButton mt="xs" />
        </Alert>
      )}
      {costs && !unread && (
        <>
          <StatGrid data-testid="cost-stats">
            <StatTile
              label="Total"
              value={usd(costs.total)}
              note={
                <>
                  <Rate value={costs.rates?.total} per={per} />
                  <span style={{ display: "block" }}>{`${costs.from} to ${costs.to}`}</span>
                </>
              }
              info="Everything spent in these days, in the category and filters chosen above."
            />
            <StatTile
              label="Cost per delivered task"
              value={costs.per_delivered === null ? "–" : usd(costs.per_delivered)}
              explains={costs.per_delivered === null}
              note={
                costs.delivered === null
                  ? "The tasks' pull requests cannot be read now"
                  : costs.delivered === 0
                    ? "No task with costs in these days has a merged pull request"
                    : (
                      <>
                        <Rate value={costs.rates?.per_delivered} per={per} />
                        <span style={{ display: "block" }}>{`${costs.delivered} ${costs.delivered === 1 ? "task" : "tasks"} merged`}</span>
                      </>
                    )
              }
              info="The total divided by the tasks that spent in these days and whose pull request merged. The total includes failed and stopped work. The arrow follows the line that best fits each day's cost per merged task."
            />
            <StatTile
              label="Daily average"
              value={usd(costs.daily_average)}
              note={<Rate value={costs.rates?.daily_average} per={per} />}
              info="The total divided by the number of days. The arrow says how fast it moves at the trend."
            />
            <StatTile
              label={`Change from the ${spanDays(costs)} days before`}
              value={costs.change_percent === null ? "–" : `${costs.change_percent > 0 ? "+" : ""}${costs.change_percent}%`}
              explains={costs.change_percent === null}
              note={
                costs.change_percent === null
                  ? `${usd(costs.previous_total)} in the ${spanDays(costs)} days before: too little to compare`
                  : `${usd(costs.previous_total)} in the ${spanDays(costs)} days before`
              }
              info="The change against the same number of days just before. It is the total less the one before, divided by the one before."
            />
            <StatTile
              label="Per month at this trend"
              value={costs.projected_month === null ? "–" : usd(costs.projected_month)}
              explains={!trend}
              note={trend ? <Rate value={costs.rates?.projected_month} per={per} /> : `Needs at least two ${per}s to show a trend`}
              info="The trend line's last value, as an amount per day, times 30. The trend line is the straight line that fits the chart's totals best. The arrow says how fast this figure moves at the trend."
            />
          </StatGrid>

          <FoldSection id="cost-chart" title={`${category === "cloud" ? "Cloud cost" : category === "ai" ? "AI cost" : "Cost"} per ${per}, by ${breakdown.label.toLowerCase()}${byUser && !own && category === "ai" ? `, for ${whose(users, people.data ?? undefined)}` : ""}`}>
          <Paper p="md" mb="lg" withBorder>
            <Group justify="flex-end" mb="xs" wrap="wrap">
              <Group gap="md" wrap="wrap" data-testid="cost-legend">
                {costs.series.map((s) => {
                  const off = hidden.includes(s.key);
                  return (
                    <UnstyledButton
                      key={s.key}
                      type="button"
                      aria-pressed={!off}
                      title={off ? "Show this series" : "Hide this series"}
                      onClick={() => toggle(s.key)}
                      style={{ display: "inline-flex", alignItems: "center", gap: 6, padding: "2px 10px", borderRadius: 999, border: "1px solid var(--mantine-color-default-border)", opacity: off ? 0.5 : 1 }}
                    >
                      <span style={{ width: 10, height: 10, borderRadius: 2, background: off ? "transparent" : seriesColor(s.key, order), border: off ? "1px solid var(--mantine-color-dimmed)" : "none" }} />
                      <Text size="xs" td={off ? "line-through" : undefined}>{label(s.key)}</Text>
                    </UnstyledButton>
                  );
                })}
                {hidden.length > 0 && <Button size="compact-xs" variant="subtle" onClick={() => set({ hide: null })}>Show all</Button>}
                {shownCosts?.trend && (
                  <Group gap={6} wrap="nowrap">
                    <span style={{ width: 18, borderTop: "2px dashed var(--mantine-color-text)" }} />
                    <Text size="xs">Trend</Text>
                  </Group>
                )}
              </Group>
            </Group>
            {shownCosts && hidden.length > 0 && shownCosts.series.length === 0 ? <Empty>Every series is hidden. Press Show all to see them.</Empty> : costs.total > 0 && shownCosts ? <CostChart costs={shownCosts} order={order} label={label} /> : <Empty>Nothing was spent in this range{Object.keys(filters).length ? " with these filters" : ""}.</Empty>}
          </Paper>
          </FoldSection>

          <SimpleGrid cols={{ base: 1, md: 2 }} spacing="lg" mb="lg">
            <FoldSection id="cost-breakdown" title="Where the money went">
              <Stack gap="xs" data-testid="cost-breakdown">
                {shownCosts?.series.map((s) => (
                  <div key={s.key}>
                    <Group justify="space-between" gap="sm" wrap="nowrap">
                      {breakdown.group_by === "goal" && s.key.startsWith("g-") ? (
                        <Anchor component={Link} to={`/goals/${s.key}`} size="sm" lineClamp={1}>{label(s.key)}</Anchor>
                      ) : (
                        <Text size="sm" lineClamp={1}>{label(s.key)}</Text>
                      )}
                      <Text size="sm" fw={600} style={{ whiteSpace: "nowrap" }}>
                        {usd(s.total)} <Text span size="xs" c="dimmed" fw={400}>{shownCosts!.total ? Math.round((100 * s.total) / shownCosts!.total) : 0}%</Text>
                      </Text>
                    </Group>
                    <div style={{ height: 6, borderRadius: 3, background: "var(--mantine-color-default-border)", marginTop: 4 }}>
                      <div style={{ height: 6, borderRadius: 3, width: `${shownCosts!.total ? (100 * s.total) / shownCosts!.total : 0}%`, background: seriesColor(s.key, order) }} />
                    </div>
                  </div>
                ))}
                {shownCosts?.series.length === 0 && <Text size="sm" c="dimmed">{hidden.length > 0 && costs.series.length > 0 ? "Every series is hidden." : "Nothing was spent in this range."}</Text>}
                {shownCosts && shownCosts.series.length > 0 && (
                  <Group justify="space-between" pt={6} style={{ borderTop: "1px solid var(--mantine-color-default-border)" }} data-testid="cost-breakdown-total">
                    <Text size="sm" fw={650}>Total</Text>
                    <Text size="sm" fw={650}>{usd(shownCosts.total)}</Text>
                  </Group>
                )}
              </Stack>
            </FoldSection>
            {/* The cloud bill is the deployment's, not any task's. */}
            {category !== "cloud" && <FoldSection id="cost-top-tasks" title="Most expensive tasks">
              {costs.top_tasks.length ? (
                <DataTable head={["Task", "Cost"]} minWidth={0}>
                  {costs.top_tasks.map((t) => (
                    <Table.Tr key={t.task_id}>
                      <Table.Td><Anchor component={Link} to={`/tasks/${t.task_id}?tab=spend`} size="sm">{t.title ?? t.task_id}</Anchor></Table.Td>
                      <Table.Td><Text size="sm" fw={600}>{usd(t.usd)}</Text></Table.Td>
                    </Table.Tr>
                  ))}
                  <Table.Tr data-testid="top-tasks-total" style={{ borderTop: "2px solid var(--mantine-color-default-border)" }}>
                    <Table.Td><Text size="sm" fw={650}>Total of these {costs.top_tasks.length}</Text></Table.Td>
                    <Table.Td><Text size="sm" fw={650}>{usd(costs.top_tasks.reduce((all, t) => all + t.usd, 0))}</Text></Table.Td>
                  </Table.Tr>
                </DataTable>
              ) : null}
            </FoldSection>}
          </SimpleGrid>

          {!own && (
            <FoldSection id="cost-sources" title="Cost sources">
              <Stack gap={6} mb="lg" data-testid="cost-sources">
                {Object.entries(costs.sources).filter(([name]) => category === "all" || (name === "model") === (category === "ai")).map(([name, s]) => (
                  <Text key={name} size="sm">
                    <Text span fw={600}>{NAMES[name] ?? name[0].toUpperCase() + name.slice(1)}</Text>: {s.note}
                    {s.harvested_at && <Text span c="dimmed"> Last read {when(s.harvested_at)}.</Text>}
                    {s.error && <Text span c="red"> The last read failed: <Said raw={s.error} inline /></Text>}
                  </Text>
                ))}
              </Stack>
            </FoldSection>
          )}
        </>
      )}
      {after?.(span, own, category)}
    </>
  );
}

// Where a figure is heading: an arrow and how fast it moves per bucket (the server's rates). A rising cost is red and
// a falling one green; less than half a cent either way is flat.
export function Rate({ value, per }: { value: number | null | undefined; per: string }) {
  if (value === null || value === undefined) return null;
  const flat = Math.abs(value) < 0.005;
  const heading = flat ? "flat" : value > 0 ? "rising" : "falling";
  const Icon = flat ? IconArrowRight : value > 0 ? IconTrendingUp : IconTrendingDown;
  return (
    <Group gap={4} component="span" wrap="nowrap" data-rate={heading}>
      <Text span c={flat ? "dimmed" : value > 0 ? "red" : "teal"} style={{ display: "inline-flex" }} aria-hidden>
        <Icon size={16} stroke={2.25} />
      </Text>
      {flat ? "Flat" : `${value > 0 ? "Rising" : "Falling"} ${usd(Math.abs(value))} per ${per}`}
    </Group>
  );
}
