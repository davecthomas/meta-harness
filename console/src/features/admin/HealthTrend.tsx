import { Box, Group, Text, VisuallyHidden } from "@mantine/core";
import type { HealthProblem } from "./api";
import { decimal } from "../../display";

// A problem's week on its card: a line with a shaded area in six-hour steps, a dashed mark where its fix deployed,
// and the planner's one word on its course with the rates behind it (health/trend.py). The card decides nothing.
const WIDTH = 280;
const HEIGHT = 44;
const TONES: Record<string, string | undefined> = {
  attention: "var(--mantine-color-orange-6)",
  good: "var(--mantine-color-blue-5)",
  plain: undefined,
};

export function HealthTrend({ trend }: { trend: NonNullable<HealthProblem["trend"]> }) {
  const { points } = trend;
  const top = Math.max(1, ...points);
  const x = (i: number) => (points.length > 1 ? (i / (points.length - 1)) * WIDTH : 0);
  const y = (v: number) => HEIGHT - 2 - (v / top) * (HEIGHT - 4);
  const line = points.map((v, i) => `${i ? "L" : "M"}${decimal(x(i), 1)},${decimal(y(v), 1)}`).join(" ");
  const area = `${line} L${WIDTH},${HEIGHT} L0,${HEIGHT} Z`;
  const fix = trend.fix_at === null || trend.fix_at === undefined ? null : x(trend.fix_at);
  return (
    <Box data-testid="health-trend" maw={360}>
      <svg viewBox={`0 0 ${WIDTH} ${HEIGHT}`} width="100%" height={HEIGHT} preserveAspectRatio="none" aria-hidden>
        <path d={area} fill="var(--series-1)" fillOpacity={0.18} stroke="none" />
        <path d={line} fill="none" stroke="var(--series-1)" strokeWidth={1.5} vectorEffect="non-scaling-stroke" />
        {fix !== null && <line x1={fix} x2={fix} y1={0} y2={HEIGHT} stroke="var(--mantine-color-text)" strokeDasharray="3 3" strokeWidth={1} vectorEffect="non-scaling-stroke" data-testid="health-trend-fix" />}
      </svg>
      <Group justify="space-between" gap={0}>
        <Text size="xs" c="dimmed">7 days ago</Text>
        <Text size="xs" c="dimmed">now</Text>
      </Group>
      <VisuallyHidden>{`Trend over the last 7 days: ${trend.word}. ${trend.rates}. Latest six hours: ${points.length ? points[points.length - 1] : 0}.`}</VisuallyHidden>
      <Text size="xs" data-testid="health-trend-says" aria-hidden>
        <Text span size="xs" fw={600} c={TONES[trend.tone]}>{trend.word}</Text>
        <Text span size="xs" c="dimmed">{` ${trend.rates}`}</Text>
      </Text>
    </Box>
  );
}
