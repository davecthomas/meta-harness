import { Center, Loader, Modal, Text } from "@mantine/core";
import { api } from "../../api";
import { ErrorAlert } from "../../components/ui";
import { BUCKET_COLUMN, SeriesChart, bucketLabel, type ChartSeries } from "../../components/SeriesChart";
import { cell, timeCell } from "../../components/ChartTable";
import type { MetricSeries } from "./api";
import { useData } from "../../data";

// One big Performance figure over the days in view, drawn by the console's one chart (SeriesChart): its value each
// day (or week, over a long range), the median beside it where it has one, the whole range's average and median as
// flat lines, and the trend line through the values. A day with no task is a gap in the line, not a zero. The
// range's average and median are over its tasks, and the trend is the server's, so the chart is given all three.

// Each line's color in the series palette (styles.css).
const COLORS: Record<string, string> = { value: "var(--series-1)", median: "var(--series-2)" };

export interface ChartedFigure {
  // The key in the series answer, and how a value reads.
  metric: string;
  label: string;
  show: (value: number | null) => string;
}

export function MetricLines({ series, metric, show, bucket, buckets, label }: { series: MetricSeries; metric: ChartedFigure["metric"]; label?: string; show: (value: number | null) => string; bucket: string; buckets: string[] }) {
  const rate = metric === "first_try_green";
  const values = (rate ? series.rate : series.average) ?? [];
  const medians = rate ? [] : (series.median ?? []);
  const overallAverage = rate ? (series.overall.rate ?? null) : (series.overall.average ?? null);
  const overallMedian = rate ? null : (series.overall.median ?? null);
  const n = values.length;
  const name = label ?? "The figure";
  const unit = bucket === "week" ? "week" : "day";
  const latestAt = values.reduce<number>((at, v, i) => (v === null ? at : i), -1);
  const latest = latestAt < 0 ? "no task in view" : `latest ${show(values[latestAt])}${rate ? "" : " average"} on ${bucketLabel(buckets[latestAt] ?? "", "day")}`;
  const lines: ChartSeries[] = [{ key: "value", values }, ...(medians.some((v) => v !== null) ? [{ key: "median", values: medians }] : [])];
  const names: Record<string, string> = { value: `Each ${unit}`, median: `Median each ${unit}` };
  const trend = series.trend ? { start: series.trend.intercept, end: series.trend.intercept + series.trend.slope * (n - 1) } : null;
  const figure = (v: number | null | undefined) => (v === null || v === undefined ? cell("No task", null) : cell(show(v), v));
  const tableRows = values.map((v, i) => [
    timeCell(bucketLabel(buckets[i] ?? "", "day"), buckets[i] ?? ""),
    figure(v),
    ...(rate ? [] : [figure(medians[i])]),
    cell(String(series.count[i] ?? 0), series.count[i] ?? 0),
  ]);
  return (
    <SeriesChart
      buckets={buckets}
      bucket={unit}
      series={lines}
      look="line"
      label={(key) => names[key]}
      color={(key) => COLORS[key]}
      show={(v) => show(v)}
      title={() => `${name} each ${unit} over the days in view, ${latest}`}
      caption={`${name} each ${unit}`}
      guides={{
        average: { label: "Average over the range", value: overallAverage },
        median: { label: "Median over the range", value: overallMedian },
        trend: { label: "Trend", value: trend },
      }}
      nothing="No task"
      tip={(i) => (
        <>
          <Text size="xs" fw={600}>{bucketLabel(buckets[i] ?? "", "day")}{bucket === "week" ? ", the week from" : ""}</Text>
          <Text size="xs">{values[i] === null ? "No task" : `${show(values[i])}${rate ? "" : " average"}`}</Text>
          {!rate && medians[i] !== null && medians[i] !== undefined && <Text size="xs">{show(medians[i])} median</Text>}
          <Text size="xs" c="dimmed">{series.count[i]} {series.count[i] === 1 ? "task" : "tasks"}</Text>
        </>
      )}
      numbers={{ columns: [BUCKET_COLUMN[unit], rate ? "Share" : "Average", ...(rate ? [] : ["Median"]), "Tasks"], rows: tableRows }}
      testId="metric-chart"
      legendTestId="metric-legend"
    />
  );
}

// Whether a big figure over the days from `from` to `to` is counted a day or a week at a time: a range over five
// weeks is counted a week at a time, so each point stands on enough tasks to mean something. The chart and the rate on
// each big number both use it, so the rate is the slope of the chart's trend line.
export function bucketFor(from: string, to: string): "day" | "week" {
  const days = Math.round((Date.parse(to) - Date.parse(from)) / 86_400_000) + 1;
  return days > 35 ? "week" : "day";
}

// The words that end each big number's "i": how its rate is worked out, from each day's or week's value (what).
export function rateInfo(unit: "day" | "week", what = "average"): string {
  return `For the rate, Muxxy takes each ${unit}'s ${what} and finds the straight line that fits them best. The rate is how much that line moves in a ${unit}.`;
}

// The dialog a big figure opens: the figure over the days in view, a day or a week at a time (bucketFor).
export function MetricDialog({ figure, from, to, onClose }: { figure: ChartedFigure; from: string; to: string; onClose: () => void }) {
  const bucket = bucketFor(from, to);
  const { data: found, error: failed } = useData(api.performanceSeries({ from, to, bucket }), { keep: true });
  const error = failed && `${failed.replace(/\.$/, "")}. Close this and press the figure again.`;
  const series = found?.metrics[figure.metric];
  return (
    <Modal opened onClose={onClose} title={`${figure.label}, ${from} to ${to}`} size="xl" data-testid="metric-dialog">
      <ErrorAlert error={error} />
      {!found && !error && <Center h={200}><Loader /></Center>}
      {series && <MetricLines series={series} metric={figure.metric} label={figure.label} show={figure.show} bucket={found!.bucket} buckets={found!.buckets} />}
    </Modal>
  );
}
