// Created by the meta-harness in run t-23d14974fd3b:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import type { Costs } from "./api";

// The costs with some series left out, for the chart and the list under it. Each bucket's total, the total and
// the trend line are worked out again from the series that stay, so every figure drawn adds up.
const cents = (n: number) => Math.round(n * 10_000) / 10_000;
const sum = (values: number[]) => values.reduce((all, v) => all + v, 0);

// The least-squares line through the totals: its slope per bucket and its value at the first and last bucket.
function trendOf(totals: number[]): Costs["trend"] {
  const n = totals.length;
  if (n < 2) return null;
  const mean = sum(totals) / n;
  const mid = (n - 1) / 2;
  const slope = sum(totals.map((t, i) => (i - mid) * (t - mean))) / sum(totals.map((_, i) => (i - mid) ** 2));
  const start = mean - slope * mid;
  return { slope: cents(slope), start: cents(start), end: cents(start + slope * (n - 1)) };
}

export function withoutSeries(costs: Costs, hidden: string[]): Costs {
  if (!hidden.length) return costs;
  const series = costs.series.filter((s) => !hidden.includes(s.key));
  const totals = costs.buckets.map((_, i) => cents(sum(series.map((s) => s.usd[i] ?? 0))));
  const line = costs.hourly;
  const hourly = line
    ? {
        ...line,
        series: line.series.filter((s) => !hidden.includes(s.key)),
        totals: line.hours.map((_, i) => cents(sum(line.series.filter((s) => !hidden.includes(s.key)).map((s) => s.usd[i] ?? 0)))),
      }
    : line;
  return { ...costs, series, totals, total: cents(sum(totals)), trend: trendOf(totals), hourly };
}
