import { useState } from "react";
import { Group, Text } from "@mantine/core";
import type { UserActivityAnswer } from "../../api";
import { SeriesChart, bucketLabel, seriesColor } from "../../components/SeriesChart";
import { Empty } from "../../components/ui";
import { date, percent } from "../../display";

const BUCKET_COLUMN = { day: "Day", week: "Week from", month: "Month" };
const NONE_YET = "No score yet";

// Each Muxxy dev's trust score over the span of the User activity tab (planner/trust_over_time.py): a line per dev,
// with a chip that hides it, and a line at the score that makes a dev trusted, both as served. A dev has a point from
// the day they have a score. Scores do not add up, so the popup and the table give each one and no total.
// order: every name the tab colors, so a person keeps one color in each of its charts.
export function TrustChart({ found, trust, order }: { found: UserActivityAnswer; trust: NonNullable<UserActivityAnswer["trust"]>; order: string[] }) {
  const [hidden, setHidden] = useState<string[]>([]);
  const { buckets, bucket } = found;
  const { bar, devs } = trust;
  if (!devs.length) return <Empty>No Muxxy dev has a score yet.</Empty>;
  const names = [...order, ...devs.map((dev) => dev.user).filter((user) => !order.includes(user))];
  const color = (user: string) => seriesColor(user, names);
  const shown = devs.filter((dev) => !hidden.includes(dev.user));
  const text = (share: number | null | undefined) => (typeof share === "number" ? percent(share) : NONE_YET);
  return (
    <SeriesChart
      buckets={buckets}
      bucket={bucket}
      series={devs.map((dev) => ({ key: dev.user, values: dev.shares }))}
      look="line"
      label={(user) => user}
      color={color}
      show={percent}
      tick={percent}
      title={() => `Each Muxxy dev's trust score per ${bucket} from ${date(found.from)} to ${date(found.to)}. Trusted at ${percent(bar)}`}
      caption={`Trust score per ${bucket}`}
      guides={{ average: { label: `Trusted at ${percent(bar)}`, value: bar } }}
      hide={{ hidden, onChange: setHidden }}
      nothing={NONE_YET}
      tip={(i) => (
        <>
          <Text size="xs" c="dimmed" mb={4}>{bucketLabel(buckets[i] ?? "", bucket)}</Text>
          {shown.map((dev) => (
            <Group key={dev.user} gap={6} wrap="nowrap">
              <span style={{ width: 8, height: 8, borderRadius: 2, background: color(dev.user), flexShrink: 0 }} />
              <Text size="xs" fw={typeof dev.shares[i] === "number" ? 600 : undefined} style={{ whiteSpace: "nowrap" }}>{text(dev.shares[i])}</Text>
              <Text size="xs" c="dimmed" truncate>{dev.user}</Text>
            </Group>
          ))}
        </>
      )}
      table={{ columns: [BUCKET_COLUMN[bucket], ...shown.map((dev) => dev.user)], rows: buckets.map((at, i) => [bucketLabel(at, bucket), ...shown.map((dev) => text(dev.shares[i]))]) }}
      testId="trust-chart"
      legendTestId="trust-legend"
    />
  );
}
