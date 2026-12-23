import { useState } from "react";
import { Box, Center, Loader, Paper, Text, Title } from "@mantine/core";
import { api } from "../../api";
import { useData } from "../../data";
import { ReadFailed } from "../../components/ReadFailed";
import { SeriesChart, countText, perBucket, seriesColor, summed } from "../../components/SeriesChart";
import { StatTile } from "../../components/StatTile";
import { date, dateRange } from "../../display";

// The All repos view's one series: every repo's merges added up.
const ALL = "all";
const VIEWS = [
  { value: "all", label: "All repos" },
  { value: "repo", label: "By repo" },
];

// The pull requests Muxxy has merged, in every repo and all time, from its own records (GET /v1/activity/merged):
// how many, and how many merged in each day, week or month from the first one to today. All repos draws one series,
// their sum; By repo draws one for each repo, with a chip that hides it, and the total and the trend count only the
// repos shown. Trend only leaves the trend line, the average and the median. mine: only the asker's goals (Only
// mine); everyone: the asker reads every user's, which the Total's note says.
export function Merged({ mine = false, everyone = false }: { mine?: boolean; everyone?: boolean }) {
  const { data: found, error, more } = useData(api.merged(mine), { keep: true });
  const [view, setView] = useState(ALL);
  const [hidden, setHidden] = useState<string[]>([]);
  const [trendOnly, setTrendOnly] = useState(false);
  if (!found && !error) return <Center h={120}><Loader aria-label="Loading the merged pull requests" /></Center>;
  const repos = found?.repos ?? [];
  const byRepo = view !== ALL;
  const each = repos.map((r) => ({ key: r.repo, values: r.merged }));
  const series = byRepo ? each : [summed(ALL, each, found?.buckets.length ?? 0)];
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
          <Text fw={600}>{mine ? "None of your goals has a merged pull request yet" : "No pull request merged yet"}</Text>
          <Text size="sm" c="dimmed">{mine ? "Each pull request Muxxy merges for one of your goals counts here." : "Each pull request Muxxy merges counts here."}</Text>
        </Paper>
      )}
      {found && found.total > 0 && (
        <>
          <Box maw={280} mb="md" data-testid="merged-total">
            <StatTile
              label="Total"
              value={String(total)}
              note={mine ? `Your goals, since ${date(found.from)}` : everyone ? `All users, since ${date(found.from)}` : `Since ${date(found.from)}`}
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
              show={countText}
              title={(totals) => `Pull requests merged per ${per} from ${dateRange(found.from, found.to)}, ${totals.reduce((sum, t) => sum + t, 0)} in all`}
              caption={`Pull requests merged per ${per}`}
              guides={perBucket(per)}
              hide={byRepo ? { hidden, onChange: setHidden } : undefined}
              views={{ label: "Repos", value: view, data: VIEWS, onChange: setView }}
              trendOnly={{ on: trendOnly, onChange: setTrendOnly }}
              nothing="None merged"
              numbers={{ each: "Repo", figure: "Pull requests merged" }}
              testId="merged-chart"
              legendTestId="merged-legend"
            />
          </Paper>
        </>
      )}
    </Box>
  );
}
