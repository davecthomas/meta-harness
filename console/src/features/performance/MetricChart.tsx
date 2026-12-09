import { useEffect, useState } from "react";
import { Group, Loader, Center, Modal, Stack, Text } from "@mantine/core";
import { useElementSize } from "@mantine/hooks";
import { api } from "../../api";
import { ChartTable } from "../../components/ChartTable";
import { ErrorAlert } from "../../components/ui";
import { errorText } from "../../components/ReadFailed";
import { axisTicks, bucketLabel } from "./CostChart";
import type { MetricSeries, PerformanceSeries } from "./api";
import { notMoved } from "../../client";

// One big Performance figure over the days in view: its value each day (or week, over a long range), the
// median beside it where it has one, the whole range's average and median as flat lines, and the trend line
// through the values. A day with no task is a gap in the line, not a zero.

const HEIGHT = 280;
const PAD = { top: 14, right: 16, bottom: 30, left: 56 };

// A chart's lines: what each is, how it is drawn, and its color in the series palette (styles.css).
const LINES = {
  value: { label: "Each day", color: "var(--series-1)", dash: undefined, width: 2.25 },
  median: { label: "Median each day", color: "var(--series-2)", dash: undefined, width: 1.75 },
  average: { label: "Average over the range", color: "var(--series-3)", dash: "2 3", width: 1.5 },
  rangeMedian: { label: "Median over the range", color: "var(--series-4)", dash: "2 3", width: 1.5 },
  trend: { label: "Trend", color: "var(--mantine-color-text)", dash: "6 4", width: 1.5 },
};

export interface ChartedFigure {
  // The key in the series answer, and how a value reads.
  metric: string;
  label: string;
  show: (value: number | null) => string;
}

// The parts of a path through the values, broken at each gap.
function segments(values: (number | null)[], x: (i: number) => number, y: (v: number) => number): string {
  let d = "";
  let open = false;
  values.forEach((v, i) => {
    if (v === null) {
      open = false;
      return;
    }
    d += `${open ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`;
    open = true;
  });
  return d;
}

export function MetricLines({ series, metric, show, bucket, buckets, label }: { series: MetricSeries; metric: ChartedFigure["metric"]; label?: string; show: (value: number | null) => string; bucket: string; buckets: string[] }) {
  const { ref, width: measured } = useElementSize();
  const [hover, setHover] = useState<number | null>(null);
  const width = measured || 720;
  const rate = metric === "first_try_green";
  const values = (rate ? series.rate : series.average) ?? [];
  const medians = rate ? [] : (series.median ?? []);
  const overallAverage = rate ? (series.overall.rate ?? null) : (series.overall.average ?? null);
  const overallMedian = rate ? null : (series.overall.median ?? null);
  const n = values.length;
  const plotW = Math.max(width - PAD.left - PAD.right, 10);
  const plotH = HEIGHT - PAD.top - PAD.bottom;
  const trendAt = (i: number) => (series.trend ? series.trend.intercept + series.trend.slope * i : null);
  const seen = [...values, ...medians, overallAverage, overallMedian, trendAt(0), trendAt(n - 1)].filter((v): v is number => v !== null);
  const ticks = axisTicks(Math.max(...seen, 0));
  const top = ticks[ticks.length - 1] || 1;
  const x = (i: number) => PAD.left + (n <= 1 ? plotW / 2 : (i / (n - 1)) * plotW);
  const y = (v: number) => PAD.top + plotH - (Math.max(v, 0) / top) * plotH;
  const every = Math.max(1, Math.ceil(n / 8));
  const name = label ?? "The figure";
  const unit = bucket === "week" ? "week" : "day";
  const latestAt = values.reduce<number>((at, v, i) => (v === null ? at : i), -1);
  const latest = latestAt < 0 ? "no task in view" : `latest ${show(values[latestAt])}${rate ? "" : " average"} on ${bucketLabel(buckets[latestAt] ?? "", "day")}`;
  const tableRows = values.map((v, i) => {
    const row = [bucketLabel(buckets[i] ?? "", "day"), v === null ? "No task" : show(v)];
    if (!rate) row.push(medians[i] === null || medians[i] === undefined ? "No task" : show(medians[i]));
    row.push(String(series.count[i] ?? 0));
    return row;
  });
  const flat = (v: number | null, line: keyof typeof LINES) =>
    v === null ? null : <line x1={PAD.left} x2={PAD.left + plotW} y1={y(v)} y2={y(v)} stroke={LINES[line].color} strokeWidth={LINES[line].width} strokeDasharray={LINES[line].dash} data-testid={`line-${line}`} />;
  const shown = (key: keyof typeof LINES) =>
    key === "median" ? medians.some((v) => v !== null) : key === "rangeMedian" ? overallMedian !== null : key === "trend" ? series.trend !== null : key === "average" ? overallAverage !== null : true;
  return (
    <Stack gap="xs">
      <Group gap="md" wrap="wrap" data-testid="metric-legend">
        {(Object.keys(LINES) as (keyof typeof LINES)[]).filter(shown).map((key) => (
          <Group key={key} gap={6} wrap="nowrap">
            <svg width={20} height={8} aria-hidden>
              <line x1={0} x2={20} y1={4} y2={4} stroke={LINES[key].color} strokeWidth={2} strokeDasharray={LINES[key].dash} />
            </svg>
            <Text size="xs">{key === "value" && bucket === "week" ? "Each week" : key === "median" && bucket === "week" ? "Median each week" : LINES[key].label}</Text>
          </Group>
        ))}
      </Group>
      <div ref={ref} style={{ position: "relative" }}>
        <svg width="100%" height={HEIGHT} role="img" aria-label={`${name} each ${unit} over the days in view, ${latest}`} data-testid="metric-chart">
          {ticks.map((t) => (
            <g key={t}>
              <line x1={PAD.left} x2={PAD.left + plotW} y1={y(t)} y2={y(t)} stroke="var(--mantine-color-default-border)" strokeWidth={1} />
              <text x={PAD.left - 8} y={y(t) + 4} textAnchor="end" fontSize={11} fill="var(--mantine-color-dimmed)">{show(t)}</text>
            </g>
          ))}
          {values.map((_, i) =>
            i % every === 0 ? (
              <text key={i} x={x(i)} y={HEIGHT - 8} textAnchor="middle" fontSize={11} fill="var(--mantine-color-dimmed)">{bucketLabel(buckets[i] ?? "", "day")}</text>
            ) : null,
          )}
          {flat(overallAverage, "average")}
          {flat(overallMedian, "rangeMedian")}
          {series.trend && n > 1 && (
            <line x1={x(0)} x2={x(n - 1)} y1={y(trendAt(0)!)} y2={y(trendAt(n - 1)!)} stroke={LINES.trend.color} strokeWidth={LINES.trend.width} strokeDasharray={LINES.trend.dash} data-testid="line-trend" />
          )}
          {medians.length > 0 && <path d={segments(medians, x, y)} fill="none" stroke={LINES.median.color} strokeWidth={LINES.median.width} data-testid="line-median" />}
          <path d={segments(values, x, y)} fill="none" stroke={LINES.value.color} strokeWidth={LINES.value.width} data-testid="line-value" />
          {values.map((v, i) => (v === null ? null : <circle key={i} cx={x(i)} cy={y(v)} r={hover === i ? 4.5 : 3} fill={LINES.value.color} />))}
          {values.map((_, i) => (
            <rect
              key={`hit-${i}`}
              x={x(i) - (n <= 1 ? plotW / 2 : plotW / (n - 1) / 2)}
              y={PAD.top}
              width={n <= 1 ? plotW : plotW / (n - 1)}
              height={plotH}
              fill="transparent"
              onPointerEnter={() => setHover(i)}
              onPointerLeave={() => setHover(null)}
            />
          ))}
        </svg>
        {hover !== null && (
          <div role="tooltip" style={{ position: "absolute", left: Math.min(x(hover) + 8, width - 200), top: 8, background: "var(--mantine-color-body)", border: "1px solid var(--mantine-color-default-border)", borderRadius: 6, padding: "6px 10px", pointerEvents: "none" }}>
            <Text size="xs" fw={600}>{bucketLabel(buckets[hover] ?? "", "day")}{bucket === "week" ? ", the week from" : ""}</Text>
            <Text size="xs">{values[hover] === null ? "No task" : `${show(values[hover])}${rate ? "" : " average"}`}</Text>
            {!rate && medians[hover] !== null && medians[hover] !== undefined && <Text size="xs">{show(medians[hover])} median</Text>}
            <Text size="xs" c="dimmed">{series.count[hover]} {series.count[hover] === 1 ? "task" : "tasks"}</Text>
          </div>
        )}
      </div>
      <ChartTable
        caption={`${name} each ${unit}`}
        columns={[unit === "week" ? "Week from" : "Day", rate ? "Share" : "Average", ...(rate ? [] : ["Median"]), "Tasks"]}
        rows={tableRows}
      />
    </Stack>
  );
}

// The dialog a big figure opens: the figure over the days in view. A range over five weeks is shown a week
// at a time, so each point stands on enough tasks to mean something.
export function MetricDialog({ figure, from, to, onClose }: { figure: ChartedFigure; from: string; to: string; onClose: () => void }) {
  const days = Math.round((Date.parse(to) - Date.parse(from)) / 86_400_000) + 1;
  const bucket: "day" | "week" = days > 35 ? "week" : "day";
  const [found, setFound] = useState<PerformanceSeries | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    notMoved(api.performanceSeries({ from, to, bucket })).then(setFound, (err) => setError(`${errorText(err).replace(/\.$/, "")}. Close this and press the figure again.`));
  }, [from, to, bucket]);
  const series = found?.metrics[figure.metric];
  return (
    <Modal opened onClose={onClose} title={`${figure.label}, ${from} to ${to}`} size="xl" data-testid="metric-dialog">
      <ErrorAlert error={error} />
      {!found && !error && <Center h={200}><Loader /></Center>}
      {series && <MetricLines series={series} metric={figure.metric} label={figure.label} show={figure.show} bucket={found!.bucket} buckets={found!.buckets} />}
    </Modal>
  );
}
