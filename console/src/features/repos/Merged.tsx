import { useState } from "react";
import { Box, Center, Loader, Paper, Text, Title } from "@mantine/core";
import { api } from "../../api";
import { useData } from "../../data";
import { ReadFailed } from "../../components/ReadFailed";
import { SeriesChart, seriesColor } from "../../components/SeriesChart";
import { StatTile } from "../../components/StatTile";

// The All repos view's one series: every repo's merges added up.
const ALL = "all";
const VIEWS = [
  { value: "all", label: "All repos" },
  { value: "repo", label: "By repo" },
];

// A count on the axis or in the table. The average and the median can fall between two whole numbers.
const count = (value: number) => (Number.isInteger(value) ? String(value) : value.toFixed(1));
const longDay = (iso: string) => new Date(`${iso}T00:00:00`).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });

// The pull requests Muxxy has merged, in every repo and all time, from its own records (GET /v1/activity/merged):
// how many, and how many merged in each day, week or month from the first one to today. All repos draws one series,
// their sum; By repo draws one for each repo, with a chip that hides it, and the total and the trend count only the
// repos shown. Trend only leaves the trend line, the average and the median.
export function Merged() {
  const { data: found, error, more } = useData(api.merged());
  const [view, setView] = useState(ALL);
  const [hidden, setHidden] = useState<string[]>([]);
  const [trendOnly, setTrendOnly] = useState(false);
  if (!found && !error) return <Center h={120}><Loader aria-label="Loading the merged pull requests" /></Center>;
  const repos = found?.repos ?? [];
  const byRepo = view !== ALL;
  const series = byRepo
    ? repos.map((r) => ({ key: r.repo, values: r.merged }))
    : [{ key: ALL, values: (found?.buckets ?? []).map((_, i) => repos.reduce((sum, r) => sum + (r.merged[i] ?? 0), 0)) }];
  const total = byRepo ? repos.filter((r) => !hidden.includes(r.repo)).reduce((sum, r) => sum + r.total, 0) : (found?.total ?? 0);
  // A repo keeps its color whatever is hidden: its place among every repo, by name.
  const order = repos.map((r) => r.repo).sort();
  const per = found?.bucket ?? "day";
  return (
    <Box mb="xl" data-testid="merged">
      <Title order={2} fz="lg" mb="sm">Pull requests merged</Title>
      {error && <ReadFailed what="the merged pull requests" error={error} more={more} />}
      {found && found.total === 0 && (
        <Paper withBorder p="lg" radius="md" data-testid="none-merged">
          <Text fw={600}>No pull request merged yet</Text>
          <Text size="sm" c="dimmed">Each pull request Muxxy merges counts here.</Text>
        </Paper>
      )}
      {found && found.total > 0 && (
        <>
          <Box maw={280} mb="md" data-testid="merged-total">
            <StatTile
              label="Total"
              value={String(total)}
              note={`Since ${longDay(found.from)}`}
              info="Every pull request Muxxy merged in the repos shown, from the first one to today."
            />
          </Box>
          <Paper p="md" withBorder>
            <SeriesChart
              buckets={found.buckets}
              bucket={found.bucket}
              series={series}
              look="bar"
              label={(key) => (key === ALL ? "All repos" : key)}
              color={(key) => seriesColor(key, order)}
              show={count}
              title={(totals) => `Pull requests merged per ${per} from ${found.from} to ${found.to}, ${totals.reduce((sum, t) => sum + t, 0)} in all`}
              caption={`Pull requests merged per ${per}`}
              guides={{ average: { label: `Average per ${per}` }, median: { label: `Median per ${per}` }, trend: { label: "Trend" } }}
              hide={byRepo ? { hidden, onChange: setHidden } : undefined}
              views={{ label: "Repos", value: view, data: VIEWS, onChange: setView }}
              trendOnly={{ on: trendOnly, onChange: setTrendOnly }}
              nothing="None merged"
              testId="merged-chart"
              legendTestId="merged-legend"
            />
          </Paper>
        </>
      )}
    </Box>
  );
}
