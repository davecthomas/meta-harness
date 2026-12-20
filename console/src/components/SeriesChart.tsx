import { useState, type ReactNode } from "react";
import { Button, Group, SegmentedControl, Switch, Text, UnstyledButton } from "@mantine/core";
import { useElementSize } from "@mantine/hooks";
import { ChartTable, NumbersTable } from "./ChartTable";
import { Empty } from "./ui";

// The one chart of figures over time that every page draws: a value per bucket (an hour, a day, a week or a month)
// for each series, as stacked areas, stacked columns or lines. Over the data go the guides the page asks for: the
// trend line through the buckets' totals, and their average and median as flat lines. The legend names each series,
// as a chip that hides or shows it when the page lets it, and each guide. The legend area can hold a picker of what
// the series are (views) and a switch that leaves only the guides (trend only). A hidden series leaves the totals
// and the guides too, so every figure drawn adds up. Hovering or focusing a bucket shows its figures, and a table
// gives the same figures as text, so nothing is read from color alone. The page says what the series are; nothing
// here knows costs, repos or tasks.

export type Bucket = "hour" | "day" | "week" | "month";
// Stacked areas, stacked columns, lines, or the numbers as a table.
export type Look = "area" | "bar" | "line" | "table";

// One series: its key, and its value in each bucket. A bucket with no value (null) is a gap in a line.
export interface ChartSeries {
  key: string;
  values: (number | null)[];
}

// A straight line's value at the first and last bucket.
export interface TrendLine {
  start: number;
  end: number;
}

// A line drawn over the data, named in the legend. value: the page's own figure. Left out, the chart works it out
// from the totals of the series shown. null: there is none to draw.
export interface Guide<V> {
  label: string;
  value?: V | null;
}

export interface Guides {
  average?: Guide<number>;
  median?: Guide<number>;
  trend?: Guide<TrendLine>;
}

// What is folded together has no identity: a neutral. The series colors are the console's palette (styles.css).
export const OTHER_COLOR = "var(--mantine-color-gray-5)";

// A series' color: its slot among every value its dimension takes, so a filter never repaints the ones left.
export function seriesColor(key: string, order: string[]): string {
  if (key === "other") return OTHER_COLOR;
  const slot = order.indexOf(key);
  return `var(--series-${((slot < 0 ? 0 : slot) % 8) + 1})`;
}

// Round axis steps: 1, 2 or 5 times a power of ten, about four of them up to the largest value.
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

// A day with its year, such as "Nov 28, 2026": where a chart's span starts.
export function longDay(iso: string): string {
  return new Date(`${iso}T00:00:00`).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });
}

// A count as text, on the axis, in a popup or the table. The average and the median can fall between two whole
// numbers.
export function countText(value: number): string {
  return Number.isInteger(value) ? String(value) : value.toFixed(1);
}

const round = (n: number) => Math.round(n * 10_000) / 10_000;
const sum = (values: number[]) => values.reduce((all, v) => all + v, 0);
const known = (values: (number | null | undefined)[]) => values.filter((v): v is number => v !== null && v !== undefined);

// One series that adds up the others in each of the buckets: the view of all of them as one, such as All repos.
export function summed(key: string, series: ChartSeries[], buckets: number): ChartSeries {
  return { key, values: Array.from({ length: buckets }, (_, i) => round(sum(series.map((s) => s.values[i] ?? 0)))) };
}

// The guides of a chart of a figure per day, week or month: its average and median per bucket, and the trend.
export function perBucket(per: string): Guides {
  return { average: { label: `Average per ${per}` }, median: { label: `Median per ${per}` }, trend: { label: "Trend" } };
}

// The least-squares line through the values, by bucket, as its value at the first and last bucket. A bucket with no
// value is left out of the fit. Null with fewer than two values, where a line says nothing.
export function trendOf(values: (number | null)[]): TrendLine | null {
  const points = values.flatMap((v, i) => (v === null ? [] : [[i, v] as const]));
  if (points.length < 2) return null;
  const meanX = sum(points.map(([x]) => x)) / points.length;
  const meanY = sum(points.map(([, y]) => y)) / points.length;
  const slope = sum(points.map(([x, y]) => (x - meanX) * (y - meanY))) / sum(points.map(([x]) => (x - meanX) ** 2));
  const start = meanY - slope * meanX;
  return { start: round(start), end: round(start + slope * (values.length - 1)) };
}

export function averageOf(values: (number | null)[]): number | null {
  const found = known(values);
  return found.length ? round(sum(found) / found.length) : null;
}

export function medianOf(values: (number | null)[]): number | null {
  const found = known(values).sort((a, b) => a - b);
  if (!found.length) return null;
  const mid = Math.floor(found.length / 2);
  return round(found.length % 2 ? found[mid] : (found[mid - 1] + found[mid]) / 2);
}

type GuideKey = keyof Guides;
const GUIDE_ORDER: GuideKey[] = ["average", "median", "trend"];
// Every guide is in the text color, told apart by its dashes, so none takes a series' color.
const GUIDE_COLOR = "var(--mantine-color-text)";
const GUIDE_LOOK: Record<GuideKey, { dash: string; width: number }> = {
  average: { dash: "2 3", width: 1.75 },
  median: { dash: "10 3 2 3", width: 1.75 },
  trend: { dash: "6 5", width: 2 },
};

// A guide as drawn: from its value at the first bucket to its value at the last, the same for a flat one.
interface Drawn {
  key: GuideKey;
  label: string;
  from: number;
  to: number;
}

function drawnGuides(guides: Guides | undefined, totals: number[]): Drawn[] {
  if (!guides) return [];
  return GUIDE_ORDER.flatMap((key): Drawn[] => {
    if (key === "trend") {
      const guide = guides.trend;
      const line = guide && (guide.value === undefined ? trendOf(totals) : guide.value);
      return guide && line && totals.length > 1 ? [{ key, label: guide.label, from: line.start, to: line.end }] : [];
    }
    const guide = guides[key];
    const level = guide && (guide.value === undefined ? (key === "average" ? averageOf : medianOf)(totals) : guide.value);
    return guide && level !== null && level !== undefined ? [{ key, label: guide.label, from: level, to: level }] : [];
  });
}

// Each series' stacked edges at every point: where its band starts and ends, the first series at the bottom.
function stackOf(points: number, count: number, valueAt: (series: number, point: number) => number) {
  const edges = Array.from({ length: count }, () => ({ low: [] as number[], high: [] as number[] }));
  for (let p = 0; p < points; p++) {
    let base = 0;
    for (let s = 0; s < count; s++) {
      edges[s].low.push(base);
      base += Math.max(valueAt(s, p), 0);
      edges[s].high.push(base);
    }
  }
  return edges;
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

const HEIGHT = 300;
const PAD = { top: 12, right: 12, bottom: 28, left: 52 };
const GAP = 2;
const LOOK_NAMES: Record<Look, string> = { area: "Area", bar: "Bars", line: "Lines", table: "Table" };
const BUCKET_COLUMN: Record<Bucket, string> = { hour: "Hour", day: "Day", week: "Week from", month: "Month" };

// The plot's edges, for what a page draws over it.
export interface Plot {
  top: number;
  bottom: number;
  right: number;
  width: number;
}

export interface SeriesChartProps {
  buckets: string[];
  bucket: Bucket;
  // Every series, the first at the bottom of a stack.
  series: ChartSeries[];
  // The look drawn, or the first one when the person picks among looks.
  look: Look;
  // The looks the person picks among under the chart; the browser keeps the pick under key.
  looks?: { key: string; offered: Look[] };
  label: (key: string) => string;
  color: (key: string) => string;
  // A value as text, in the popup and the table; tick: a value on the axis, given the axis's top.
  show: (value: number) => string;
  tick?: (value: number, top: number) => string;
  // The chart's name for a screen reader, given each bucket's total of the series shown, and the table's caption.
  title: (totals: number[]) => string;
  caption: string;
  guides?: Guides;
  // The series hidden, which the legend's chips change. Without it the legend names the series and hides none.
  hide?: { hidden: string[]; onChange: (hidden: string[]) => void };
  // A picker in the legend area of what the series are.
  views?: { label: string; value: string; data: { value: string; label: string }[]; onChange: (value: string) => void };
  // A switch in the legend area that leaves only the guides.
  trendOnly?: { on: boolean; onChange: (on: boolean) => void };
  // A finer line the areas follow between the buckets: each point's place in buckets from the first one's left
  // edge, and each series' value there. A point before that edge is left out.
  detail?: { at: number[]; series: ChartSeries[] } | null;
  // What a bucket with nothing in it says.
  nothing?: string;
  // A bucket's popup, in place of its series and their total.
  tip?: (i: number) => ReactNode;
  // The table, in place of a column for each series and their total.
  table?: { columns: string[]; rows: string[][] };
  // What a page draws over the plot, given where a place in buckets falls (0 is the first bucket's left edge).
  overlay?: (x: (place: number) => number, plot: Plot) => ReactNode;
  testId?: string;
  legendTestId?: string;
}

function keptLook(looks: SeriesChartProps["looks"], fallback: Look): Look {
  const kept = looks ? window.localStorage.getItem(looks.key) : null;
  return looks?.offered.find((l) => l === kept) ?? fallback;
}

export function SeriesChart(props: SeriesChartProps) {
  const { buckets, bucket, label, color, show } = props;
  const { ref, width: measured } = useElementSize();
  const [hover, setHover] = useState<number | null>(null);
  const [picked, setPicked] = useState<Look>(() => keptLook(props.looks, props.look));
  const look = props.looks ? picked : props.look;
  const pick = (next: string) => {
    if (props.looks) window.localStorage.setItem(props.looks.key, next);
    setPicked(next as Look);
  };
  const hidden = props.hide?.hidden ?? [];
  const shown = props.series.filter((s) => !hidden.includes(s.key));
  const only = props.trendOnly?.on ?? false;
  const nothing = props.nothing ?? "None";
  const n = buckets.length;
  const totals = buckets.map((_, i) => round(sum(shown.map((s) => s.values[i] ?? 0))));
  const guides = drawnGuides(props.guides, totals);

  const width = measured || 800;
  const plotW = Math.max(width - PAD.left - PAD.right, 10);
  const plotH = HEIGHT - PAD.top - PAD.bottom;
  const areas = look === "area" && n > 1;
  const lines = look === "line";
  const fine = areas && props.detail ? props.detail : null;
  const fineAt = fine ? fine.at.flatMap((place, k) => (place >= 0 ? [k] : [])) : [];
  const fineValues = fine ? shown.map((s) => fine.series.find((d) => d.key === s.key)?.values ?? []) : [];
  const fineTotals = fineAt.map((k) => sum(fineValues.map((values) => Math.max(values[k] ?? 0, 0))));
  const data = lines ? shown.flatMap((s) => known(s.values)) : [...totals, ...fineTotals];
  const peak = Math.max(0, ...(only ? [] : data), ...guides.flatMap((g) => [g.from, g.to]));
  const ticks = axisTicks(peak);
  const top = ticks[ticks.length - 1];
  const y = (v: number) => PAD.top + plotH - (Math.max(v, 0) / top) * plotH;
  const band = plotW / Math.max(n, 1);
  const bar = Math.max(Math.min(band - 4, 28), 2);
  const x = (i: number) => PAD.left + band * i + band / 2;
  const at = (place: number) => PAD.left + band * place;
  // About eight date labels, however many buckets; hours by hourMark.
  const every = Math.max(1, Math.ceil(n / 8));
  const mark = (b: string, i: number) => (bucket === "hour" ? hourMark(b, n) : i % every === 0 ? bucketLabel(b, bucket) : null);
  const bands = !areas
    ? []
    : fine
      ? stackOf(fineAt.length, shown.length, (s, p) => fineValues[s][fineAt[p]] ?? 0)
      : stackOf(n, shown.length, (s, i) => shown[s].values[i] ?? 0);
  const edge = (values: number[]) => values.map((v, p) => `${fine ? at(fine.at[fineAt[p]]) : x(p)},${y(v)}`);
  const valueOf = (v: number | null | undefined) => (v === null || v === undefined ? nothing : show(v));
  const point = (i: number) =>
    `${bucketLabel(buckets[i], bucket)}: ${lines ? shown.map((s) => `${label(s.key)} ${valueOf(s.values[i])}`).join(", ") : show(totals[i])}`;
  const several = shown.length > 1;
  const columns = props.table?.columns ?? [BUCKET_COLUMN[bucket], ...shown.map((s) => label(s.key)), ...(several ? ["Total"] : [])];
  const rows =
    props.table?.rows ??
    buckets.map((b, i) => [bucketLabel(b, bucket), ...shown.map((s) => valueOf(s.values[i])), ...(several ? [show(totals[i])] : [])]);
  const tipLeft = hover === null ? 0 : Math.min(Math.max(x(hover) + 12, 0), Math.max(width - 230, 0));

  const swatch = (key: string, off = false) =>
    lines ? (
      <svg width={18} height={8} aria-hidden>
        <line x1={0} x2={18} y1={4} y2={4} stroke={off ? "var(--mantine-color-dimmed)" : color(key)} strokeWidth={2} />
      </svg>
    ) : (
      <span style={{ width: 10, height: 10, borderRadius: 2, flexShrink: 0, background: off ? "transparent" : color(key), border: off ? "1px solid var(--mantine-color-dimmed)" : "none" }} />
    );
  const hide = props.hide;
  const toggle = (key: string) => hide?.onChange(hidden.includes(key) ? hidden.filter((k) => k !== key) : [...hidden, key]);
  const pickers = (props.views || props.trendOnly) && (
    <Group gap="sm" wrap="wrap">
      {props.views && (
        <SegmentedControl size="xs" aria-label={props.views.label} value={props.views.value} onChange={props.views.onChange} data={props.views.data} />
      )}
      {props.trendOnly && (
        <Switch size="sm" label="Trend only" checked={props.trendOnly.on} onChange={(e) => props.trendOnly?.onChange(e.currentTarget.checked)} />
      )}
    </Group>
  );
  const legend = (
    <Group justify={pickers ? "space-between" : "flex-end"} mb="xs" wrap="wrap" gap="xs">
      {pickers}
      <Group gap="md" wrap="wrap" data-testid={props.legendTestId}>
        {props.series.map((s) => {
          if (!hide) {
            return (
              <Group key={s.key} gap={6} wrap="nowrap">
                {swatch(s.key)}
                <Text size="xs">{label(s.key)}</Text>
              </Group>
            );
          }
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
              {swatch(s.key, off)}
              <Text size="xs" td={off ? "line-through" : undefined}>{label(s.key)}</Text>
            </UnstyledButton>
          );
        })}
        {hide && hidden.length > 0 && <Button size="compact-xs" variant="subtle" onClick={() => hide.onChange([])}>Show all</Button>}
        {guides.map((g) => (
          <Group key={g.key} gap={6} wrap="nowrap">
            <svg width={20} height={8} aria-hidden>
              <line x1={0} x2={20} y1={4} y2={4} stroke={GUIDE_COLOR} strokeWidth={2} strokeDasharray={GUIDE_LOOK[g.key].dash} />
            </svg>
            <Text size="xs">{g.label}</Text>
          </Group>
        ))}
      </Group>
    </Group>
  );
  const looks = props.looks && (
    <SegmentedControl size="xs" mt="xs" aria-label="Show the chart as" value={look} onChange={pick} data={props.looks.offered.map((l) => ({ value: l, label: LOOK_NAMES[l] }))} />
  );

  if (hide && props.series.length > 0 && shown.length === 0) {
    return (
      <div>
        {legend}
        <Empty>Every series is hidden. Press Show all to see them.</Empty>
      </div>
    );
  }
  if (look === "table") {
    return (
      <div>
        {legend}
        <NumbersTable caption={props.caption} columns={columns} rows={rows} />
        {looks}
      </div>
    );
  }
  const tipRows = hover === null ? [] : shown.filter((s) => (s.values[hover] ?? 0) > 0);
  return (
    <div>
      {legend}
      <div ref={ref} style={{ position: "relative" }}>
        <svg width={width} height={HEIGHT} role="img" aria-label={props.title(totals)} data-testid={props.testId} data-view={areas ? "area" : lines ? "line" : "bar"}>
          {ticks.map((t) => (
            <g key={t}>
              <line x1={PAD.left} x2={width - PAD.right} y1={y(t)} y2={y(t)} stroke="var(--mantine-color-default-border)" strokeWidth={1} opacity={t === 0 ? 1 : 0.5} />
              <text x={PAD.left - 8} y={y(t) + 4} textAnchor="end" fontSize={11} fill="var(--mantine-color-dimmed)">
                {props.tick ? props.tick(t, top) : show(t)}
              </text>
            </g>
          ))}
          {areas &&
            !only &&
            shown.map((s, slot) => (
              <g key={s.key}>
                <path d={`M${edge(bands[slot].high).join(" L")} L${edge(bands[slot].low).reverse().join(" L")} Z`} fill={color(s.key)} data-series={s.key} />
                {/* A line in the surface color along the band's top, so neighboring bands stay apart. */}
                <polyline points={edge(bands[slot].high).join(" ")} fill="none" stroke="var(--mantine-color-body)" strokeWidth={1.5} strokeLinejoin="round" />
              </g>
            ))}
          {(areas || lines) && hover !== null && (
            <line x1={x(hover)} x2={x(hover)} y1={PAD.top} y2={PAD.top + plotH} stroke="var(--mantine-color-text)" strokeWidth={1} opacity={0.6} />
          )}
          {buckets.map((b, i) => {
            let base = 0;
            const stacked = areas || lines || only ? [] : shown.filter((s) => (s.values[i] ?? 0) > 0);
            return (
              <g key={b} opacity={areas || lines || hover === null || hover === i ? 1 : 0.55}>
                {stacked.map((s, slot) => {
                  const from = y(base);
                  base += s.values[i] ?? 0;
                  const to = y(base);
                  // A gap in the surface color between segments; the top segment's free end is rounded.
                  const last = slot === stacked.length - 1;
                  const h = Math.max(from - to - (last ? 0 : GAP), 1);
                  const r = last ? Math.min(4, h, bar / 2) : 0;
                  const left = x(i) - bar / 2;
                  const d = `M${left},${to + h} V${to + r} Q${left},${to} ${left + r},${to} H${left + bar - r} Q${left + bar},${to} ${left + bar},${to + r} V${to + h} Z`;
                  return <path key={s.key} d={d} fill={color(s.key)} data-series={s.key} />;
                })}
                {mark(b, i) && (
                  <text x={x(i)} y={HEIGHT - 8} textAnchor="middle" fontSize={11} fill="var(--mantine-color-dimmed)">{mark(b, i)}</text>
                )}
              </g>
            );
          })}
          {lines &&
            !only &&
            shown.map((s) => (
              <g key={s.key}>
                <path d={segments(s.values, x, y)} fill="none" stroke={color(s.key)} strokeWidth={2} strokeLinejoin="round" data-series={s.key} />
                {s.values.map((v, i) => (v === null ? null : <circle key={i} cx={x(i)} cy={y(v)} r={hover === i ? 4.5 : 3} fill={color(s.key)} />))}
              </g>
            ))}
          {guides.map((g) => (
            <line
              key={g.key}
              x1={g.key === "trend" ? x(0) : PAD.left}
              x2={g.key === "trend" ? x(n - 1) : PAD.left + plotW}
              y1={y(g.from)}
              y2={y(g.to)}
              stroke={GUIDE_COLOR}
              strokeWidth={GUIDE_LOOK[g.key].width}
              strokeDasharray={GUIDE_LOOK[g.key].dash}
              strokeLinecap="round"
              data-guide={g.key}
            />
          ))}
          {/* The whole column is the hit target, wider than its bar. It reads its value as an image's name. */}
          {buckets.map((b, i) => (
            <rect
              key={b}
              x={PAD.left + band * i}
              y={PAD.top}
              width={band}
              height={plotH}
              fill="transparent"
              role="img"
              tabIndex={0}
              aria-label={point(i)}
              onPointerEnter={() => setHover(i)}
              onPointerLeave={() => setHover((now) => (now === i ? null : now))}
              onFocus={() => setHover(i)}
              onBlur={() => setHover(null)}
            />
          ))}
          {props.overlay?.(at, { top: PAD.top, bottom: PAD.top + plotH, right: width - PAD.right, width })}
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
            {props.tip ? (
              props.tip(hover)
            ) : (
              <>
                <div style={{ color: "var(--mantine-color-dimmed)", marginBottom: 4 }}>{bucketLabel(buckets[hover], bucket)}</div>
                {tipRows.map((s) => (
                  <div key={s.key} style={{ display: "flex", alignItems: "center", gap: 6, lineHeight: 1.6 }}>
                    <span style={{ width: 8, height: 8, borderRadius: 2, background: color(s.key), flexShrink: 0 }} />
                    <strong>{show(s.values[hover] ?? 0)}</strong>
                    <span style={{ color: "var(--mantine-color-dimmed)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{label(s.key)}</span>
                  </div>
                ))}
                {tipRows.length === 0 && <span style={{ color: "var(--mantine-color-dimmed)" }}>{nothing}</span>}
                {/* The stack's total, under its parts. */}
                {tipRows.length > 0 && several && (
                  <div style={{ display: "flex", gap: 6, borderTop: "1px solid var(--mantine-color-default-border)", marginTop: 4, paddingTop: 4, paddingLeft: 14 }}>
                    <strong>{show(totals[hover])}</strong>
                    <span style={{ color: "var(--mantine-color-dimmed)" }}>Total</span>
                  </div>
                )}
              </>
            )}
          </div>
        )}
      </div>
      {props.looks?.offered.includes("table") ? null : <ChartTable caption={props.caption} columns={columns} rows={rows} />}
      {looks}
    </div>
  );
}
