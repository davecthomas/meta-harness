import { useState } from "react";
import { SegmentedControl } from "@mantine/core";
import { useElementSize } from "@mantine/hooks";
import { NumbersTable } from "../../components/ChartTable";
import type { Costs } from "./api";
import { SizeMarks, markPlace } from "./SizeMarks";

// Cost over time, as stacked areas (the default), stacked columns or a table, picked by the buttons under it; the
// browser keeps the pick. Areas: a band per series, stacked, with a line in the surface color along each band's top.
// Columns: one per bucket, a segment per series, a gap in the surface color between segments, rounded at the top.
// Either way one axis, the trend line through the totals, a recessive grid, and a tooltip for the hovered bucket
// that lists every series. The legend and the breakdown list beside the chart carry the same figures as text, so
// nothing is read from color alone. One bucket has no area to draw, so it shows as a column. The Day view's areas
// follow the server's hourly line where it gives one: at each hour, what the 24 hours up to it cost, so the line
// moves through the day and still meets each day's figure at the day's column.

const HOUR_MS = 60 * 60 * 1000;

// What is folded together has no identity: a neutral. The series colors are the console's palette (styles.css).
export const OTHER_COLOR = "var(--mantine-color-gray-5)";

export const usd = (n: number) => `$${n.toFixed(2)}`;

// A series' color: its slot among every value its dimension takes, so a filter never repaints the ones left.
export function seriesColor(key: string, order: string[]): string {
  if (key === "other") return OTHER_COLOR;
  const slot = order.indexOf(key);
  return `var(--series-${((slot < 0 ? 0 : slot) % 8) + 1})`;
}

// Round axis steps: 1, 2 or 5 times a power of ten, about four of them up to the largest total.
export function axisTicks(max: number): number[] {
  if (max <= 0) return [0, 1];
  const rough = max / 4;
  const power = 10 ** Math.floor(Math.log10(rough));
  const step = [1, 2, 5, 10].map((m) => m * power).find((s) => s >= rough) ?? 10 * power;
  const ticks = [];
  for (let t = 0; t < max + step - 1e-9; t += step) ticks.push(Number(t.toFixed(6)));
  return ticks;
}

export function bucketLabel(iso: string, bucket: string): string {
  if (bucket === "hour") return new Date(iso).toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric" });
  const day = new Date(`${iso}T00:00:00`);
  if (bucket === "month") return day.toLocaleDateString("en-US", { month: "short", year: "numeric" });
  return day.toLocaleDateString("en-US", { month: "short", day: "numeric" });
}

// An hour on the axis, in the reader's own time: the day at its midnight, else the hour alone, since the labels
// around it say the day. Whether an hour is labeled at all: each midnight past two days, and each 6 hours within them.
export function hourMark(iso: string, n: number): string | null {
  const at = new Date(iso);
  if (at.getHours() % (n > 48 ? 24 : 6) !== 0) return null;
  if (at.getHours() === 0) return at.toLocaleDateString("en-US", { month: "short", day: "numeric" });
  return at.toLocaleTimeString("en-US", { hour: "numeric" });
}

const HEIGHT = 300;
type View = "area" | "bar" | "table";
const VIEWS: { value: View; label: string }[] = [
  { value: "area", label: "Area" },
  { value: "bar", label: "Bars" },
  { value: "table", label: "Table" },
];
const VIEW_KEY = "mh:cost-chart-view";

function keptView(): View {
  const kept = window.localStorage.getItem(VIEW_KEY);
  return VIEWS.some((v) => v.value === kept) ? (kept as View) : "area";
}
const PAD = { top: 12, right: 12, bottom: 28, left: 52 };
const GAP = 2;

export function CostChart({ costs, order, label }: { costs: Costs; order: string[]; label: (key: string) => string }) {
  const { ref, width: measured } = useElementSize();
  const [hover, setHover] = useState<number | null>(null);
  const [view, setView] = useState<View>(keptView);
  const pick = (next: string) => {
    window.localStorage.setItem(VIEW_KEY, next);
    setView(next as View);
  };
  const width = measured || 800;
  const n = costs.buckets.length;
  const areas = view === "area" && n > 1;
  const plotW = Math.max(width - PAD.left - PAD.right, 10);
  const plotH = HEIGHT - PAD.top - PAD.bottom;
  const line = costs.bucket === "day" ? costs.hourly : null;
  const peak = Math.max(...costs.totals, ...(line?.totals ?? []), costs.trend ? Math.max(costs.trend.start, costs.trend.end) : 0, 0);
  const ticks = axisTicks(peak);
  const top = ticks[ticks.length - 1];
  const y = (v: number) => PAD.top + plotH - (Math.max(v, 0) / top) * plotH;
  const band = plotW / Math.max(n, 1);
  const bar = Math.max(Math.min(band - 4, 28), 2);
  const x = (i: number) => PAD.left + band * i + band / 2;
  // About eight date labels, however many buckets; hours by hourMark.
  const every = Math.max(1, Math.ceil(n / 8));
  const mark = (b: string, i: number) => (costs.bucket === "hour" ? hourMark(b, n) : i % every === 0 ? bucketLabel(b, costs.bucket) : null);
  const rows = hover === null ? [] : costs.series.filter((s) => s.usd[hover] > 0);
  const tipLeft = hover === null ? 0 : Math.min(Math.max(x(hover) + 12, 0), Math.max(width - 230, 0));

  const lastAt = n - 1;
  const latest = n === 0 ? "" : `, latest ${costs.bucket} ${bucketLabel(costs.buckets[lastAt], costs.bucket)} ${usd(costs.totals[lastAt])}`;
  // Each series' stacked edges at every bucket: where its band starts and ends, the first series at the bottom.
  const stacked = costs.series.map(() => ({ low: [] as number[], high: [] as number[] }));
  costs.buckets.forEach((_, i) => {
    let base = 0;
    costs.series.forEach((s, at) => {
      stacked[at].low.push(base);
      base += Math.max(s.usd[i], 0);
      stacked[at].high.push(base);
    });
  });
  // Where an hour of the line falls: its end, in days from the first day's start, so the last hour of a day (its
  // whole day's cost) sits on that day's column. The hours before the first column's half-day are left out.
  const startMs = Date.parse(`${costs.from}T00:00:00Z`);
  const lineX = line ? line.hours.map((h) => PAD.left + band * ((Date.parse(h) + HOUR_MS - startMs) / (24 * HOUR_MS) - 0.5)) : [];
  const lineAt = lineX.flatMap((at, k) => (at >= PAD.left ? [k] : []));
  const lineStacked = costs.series.map(() => ({ low: [] as number[], high: [] as number[] }));
  if (line) {
    lineAt.forEach((k) => {
      let base = 0;
      costs.series.forEach((s, at) => {
        lineStacked[at].low.push(base);
        base += Math.max(line.series.find((l) => l.key === s.key)?.usd[k] ?? 0, 0);
        lineStacked[at].high.push(base);
      });
    });
  }
  const edge = (values: number[]) => values.map((v, i) => `${line ? lineX[lineAt[i]] : x(i)},${y(v)}`);
  const bands = line ? lineStacked : stacked;
  const views = (
    <SegmentedControl size="xs" mt="xs" aria-label="Show the costs as" value={view} onChange={pick} data={VIEWS} data-testid="cost-chart-view" />
  );
  const columns = [costs.bucket === "month" ? "Month" : costs.bucket === "week" ? "Week from" : costs.bucket === "hour" ? "Hour" : "Day", ...costs.series.map((s) => label(s.key)), "Total"];
  const rowsOf = costs.buckets.map((b, i) => [bucketLabel(b, costs.bucket), ...costs.series.map((s) => usd(s.usd[i])), usd(costs.totals[i])]);
  if (view === "table") {
    return (
      <div>
        <NumbersTable caption={`Cost per ${costs.bucket} from ${costs.from} to ${costs.to}`} columns={columns} rows={rowsOf} />
        {views}
      </div>
    );
  }
  return (
    <div>
    <div ref={ref} style={{ position: "relative" }} data-testid="cost-chart" data-view={areas ? "area" : "bar"}>
      <svg width={width} height={HEIGHT} role="img" aria-label={`Cost per ${costs.bucket} from ${costs.from} to ${costs.to}, ${usd(costs.total)} in all${latest}`}>
        {ticks.map((t) => (
          <g key={t}>
            <line x1={PAD.left} x2={width - PAD.right} y1={y(t)} y2={y(t)} stroke="var(--mantine-color-default-border)" strokeWidth={1} opacity={t === 0 ? 1 : 0.5} />
            <text x={PAD.left - 8} y={y(t) + 4} textAnchor="end" fontSize={11} fill="var(--mantine-color-dimmed)">
              ${top >= 10 ? t.toFixed(0) : t.toFixed(2)}
            </text>
          </g>
        ))}
        {areas &&
          costs.series.map((s, at) => (
            <g key={s.key}>
              <path
                d={`M${edge(bands[at].high).join(" L")} L${edge(bands[at].low).reverse().join(" L")} Z`}
                fill={seriesColor(s.key, order)}
                data-series={s.key}
              />
              {/* A line in the surface color along the band's top, so neighboring bands stay apart. */}
              <polyline points={edge(bands[at].high).join(" ")} fill="none" stroke="var(--mantine-color-body)" strokeWidth={1.5} strokeLinejoin="round" />
            </g>
          ))}
        {areas && hover !== null && (
          <line x1={x(hover)} x2={x(hover)} y1={PAD.top} y2={PAD.top + plotH} stroke="var(--mantine-color-text)" strokeWidth={1} opacity={0.6} />
        )}
        {costs.buckets.map((b, i) => {
          let base = 0;
          const shown = areas ? [] : costs.series.filter((s) => s.usd[i] > 0);
          return (
            <g key={b} opacity={areas || hover === null || hover === i ? 1 : 0.55}>
              {shown.map((s, at) => {
                const from = y(base);
                base += s.usd[i];
                const to = y(base);
                // A gap in the surface color between segments; the top segment's free end is rounded.
                const last = at === shown.length - 1;
                const h = Math.max(from - to - (last ? 0 : GAP), 1);
                const r = last ? Math.min(4, h, bar / 2) : 0;
                const left = x(i) - bar / 2;
                const d = `M${left},${to + h} V${to + r} Q${left},${to} ${left + r},${to} H${left + bar - r} Q${left + bar},${to} ${left + bar},${to + r} V${to + h} Z`;
                return <path key={s.key} d={d} fill={seriesColor(s.key, order)} data-series={s.key} />;
              })}
              {mark(b, i) && (
                <text x={x(i)} y={HEIGHT - 8} textAnchor="middle" fontSize={11} fill="var(--mantine-color-dimmed)">{mark(b, i)}</text>
              )}
            </g>
          );
        })}
        {costs.trend && n > 1 && (
          <line
            x1={x(0)}
            x2={x(n - 1)}
            y1={y(costs.trend.start)}
            y2={y(costs.trend.end)}
            stroke="var(--mantine-color-text)"
            strokeWidth={2}
            strokeDasharray="6 5"
            strokeLinecap="round"
            data-testid="trend-line"
          />
        )}
        {/* The whole column is the hit target, wider than its bar. It reads its value as an image's name. */}
        {costs.buckets.map((b, i) => (
          <rect
            key={b}
            x={PAD.left + band * i}
            y={PAD.top}
            width={band}
            height={plotH}
            fill="transparent"
            role="img"
            tabIndex={0}
            aria-label={`${bucketLabel(b, costs.bucket)}: ${usd(costs.totals[i])}`}
            onPointerEnter={() => setHover(i)}
            onPointerLeave={() => setHover((now) => (now === i ? null : now))}
            onFocus={() => setHover(i)}
            onBlur={() => setHover(null)}
          />
        ))}
        <SizeMarks
          marks={costs.marks ?? []}
          x={(mark) => {
            const place = markPlace(mark.at, costs.buckets, costs.bucket);
            return place === null ? null : PAD.left + band * place;
          }}
          top={PAD.top}
          bottom={PAD.top + plotH}
          width={width}
          right={width - PAD.right}
        />
      </svg>
      {hover !== null && (
        <div
          role="tooltip"
          style={{
            position: "absolute",
            top: PAD.top,
            left: tipLeft,
            width: 218,
            pointerEvents: "none",
            padding: "8px 10px",
            borderRadius: 8,
            background: "var(--mantine-color-body)",
            border: "1px solid var(--mantine-color-default-border)",
            boxShadow: "var(--mantine-shadow-md)",
            fontSize: 12,
          }}
        >
          <div style={{ color: "var(--mantine-color-dimmed)", marginBottom: 4 }}>{bucketLabel(costs.buckets[hover], costs.bucket)}</div>
          {rows.map((s) => (
            <div key={s.key} style={{ display: "flex", alignItems: "center", gap: 6, lineHeight: 1.6 }}>
              <span style={{ width: 8, height: 8, borderRadius: 2, background: seriesColor(s.key, order), flexShrink: 0 }} />
              <strong>{usd(s.usd[hover])}</strong>
              <span style={{ color: "var(--mantine-color-dimmed)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{label(s.key)}</span>
            </div>
          ))}
          {rows.length === 0 && <span style={{ color: "var(--mantine-color-dimmed)" }}>Nothing spent</span>}
          {/* The stack's total, under its parts. */}
          {rows.length > 0 && (
            <div style={{ display: "flex", gap: 6, borderTop: "1px solid var(--mantine-color-default-border)", marginTop: 4, paddingTop: 4, paddingLeft: 14 }}>
              <strong>{usd(costs.totals[hover])}</strong>
              <span style={{ color: "var(--mantine-color-dimmed)" }}>Total</span>
            </div>
          )}
        </div>
      )}
    </div>
    {views}
    </div>
  );
}
