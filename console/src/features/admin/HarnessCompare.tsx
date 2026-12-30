import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { Anchor, Checkbox, Group, Paper, Text } from "@mantine/core";
import { useElementSize } from "@mantine/hooks";
import { api, type HarnessCost } from "../../api";
import { useData } from "../../data";
import { ChartTable, cell, timeCell } from "../../components/ChartTable";
import { StatGrid, StatTile } from "../../components/StatTile";
import { Empty, ErrorAlert, FoldSection } from "../../components/ui";
import { axisTicks, bucketLabel } from "../../components/SeriesChart";
import { money, moneyAsSet, moneyTick, share } from "../../display";
import { SizeMarks, markPlace } from "../performance/SizeMarks";
import type { SizeMark } from "../performance/api";

// The Costs page's comparison: what the work in the range cost on Muxxy, and what the same work would have cost
// on each other coding harness (GET /v1/costs/harnesses). One figure per harness says how much more it costs, and
// a running total draws each one's cost day by day. The boxes above the chart pick which harnesses it shows, and
// the URL keeps the pick. Muxxy is always the chart's first color and each harness keeps its own after it, so
// unticking one never repaints the rest. The harnesses and their seat prices are a Configuration kind.
// withCloud: Muxxy's cost adds the Google Cloud bill, the page's All. Without it Muxxy's cost is its AI calls alone,
// the page's AI, so it compares AI with AI.

const MUXXY_COLOR = "var(--series-1)";
const harnessColor = (at: number) => `var(--series-${((at + 1) % 8) + 1})`;

// How a harness's total stands against Muxxy's, from its `more`.
export function moreWords(more: number | null): string {
  if (more === null) return "–";
  if (Math.round(Math.abs(more) * 100) === 0) return "The same";
  return `${share(Math.abs(more))} ${more > 0 ? "more" : "less"}`;
}

const seats = (n: number) => `${n} ${n === 1 ? "seat" : "seats"}`;

function running(daily: number[]): number[] {
  let sum = 0;
  return daily.map((amount) => (sum += amount));
}

function formula(h: HarnessCost): string {
  return (
    `${h.name}'s total divided by Muxxy's, less one. ${h.name}'s total is Muxxy's tokens at ${h.model}'s prices ` +
    `and the planner's other AI calls at what they cost. It adds ${seats(h.seats)} of ${h.plan || h.name} at ` +
    `${moneyAsSet(h.seat_month_usd)} per seat per month.`
  );
}

export function HarnessCompare({ from, to, withCloud }: { from: string; to: string; withCloud: boolean }) {
  const { data: found, error } = useData(api.costsHarnesses({ from, to, ...(withCloud ? {} : { source: "model" as const }) }), { keep: true });
  const [params, setParams] = useSearchParams();
  const title = "Muxxy against other coding harnesses";
  const right = <Anchor component={Link} to="/config?kind=other_harnesses" size="sm">Change the harnesses</Anchor>;
  // A read that fails says why in place of the comparison. The answer kept from the last pick would be drawn as
  // this pick's, since the Muxxy figure's note follows withCloud.
  if (!found || error) return <ErrorAlert error={error} />;
  const picked = params.get("harnesses");
  const shown = picked === null ? found.harnesses.map((h) => h.name) : picked.split(",").filter(Boolean);
  const pick = (name: string, on: boolean) => {
    const names = found.harnesses.map((h) => h.name).filter((n) => (n === name ? on : shown.includes(n)));
    const next = new URLSearchParams(params);
    if (names.length === found.harnesses.length) next.delete("harnesses");
    else next.set("harnesses", names.join(","));
    setParams(next, { replace: true });
  };
  const lines = [
    { key: "Muxxy", name: "Muxxy", color: MUXXY_COLOR, points: running(found.muxxy.daily) },
    ...found.harnesses
      .map((h, at) => ({ key: h.name, name: h.name, color: harnessColor(at), points: running(h.daily) }))
      .filter((line) => shown.includes(line.key)),
  ];
  const last = found.days[found.days.length - 1];
  const muxxyNote = !withCloud
    ? "AI calls only"
    : found.cloud_connected
      ? `AI ${money(found.muxxy.ai)} and Google Cloud ${money(found.muxxy.cloud)}`
      : "AI only: Google Cloud is not connected";
  return (
    <FoldSection id="costs-harnesses" title={title} right={right} folded data-testid="harness-compare">
      {found.days.length === 0 ? (
        <Empty>The Google Cloud bill does not cover these days yet.</Empty>
      ) : (
        <>
          <StatGrid data-testid="harness-stats">
            <StatTile
              label="Muxxy"
              value={money(found.muxxy.total)}
              note={muxxyNote}
              info={
                withCloud
                  ? "What the work in these days cost on Muxxy: its AI calls and its Google Cloud bill."
                  : "What the work in these days cost on Muxxy: its AI calls. Pick All above to add its Google Cloud bill."
              }
            />
            {found.harnesses
              .filter((h) => shown.includes(h.name))
              .map((h) => (
                <StatTile
                  key={h.name}
                  label={h.name}
                  value={moreWords(h.more)}
                  note={`${money(h.total)} for the same work`}
                  info={formula(h)}
                />
              ))}
          </StatGrid>
          <Paper p="md" mb="lg" withBorder>
            <Group justify="space-between" mb="xs" wrap="wrap" gap="sm">
              <Text fw={650}>
                Running total, {bucketLabel(found.days[0], "day")} to {bucketLabel(last, "day")}
                {last !== found.asked_to ? ", the last full day of the Google Cloud bill" : ""}
              </Text>
              <Group gap="md" wrap="wrap" data-testid="harness-picks">
                <Group gap={6} wrap="nowrap">
                  <Swatch color={MUXXY_COLOR} />
                  <Text size="sm">Muxxy</Text>
                </Group>
                {found.harnesses.map((h, at) => (
                  <Checkbox
                    key={h.name}
                    checked={shown.includes(h.name)}
                    onChange={(e) => pick(h.name, e.currentTarget.checked)}
                    label={
                      <Group gap={6} wrap="nowrap" component="span">
                        <Swatch color={harnessColor(at)} />
                        {h.name}
                      </Group>
                    }
                  />
                ))}
              </Group>
            </Group>
            <RunningChart days={found.days} lines={lines} marks={found.marks ?? []} />
          </Paper>
        </>
      )}
    </FoldSection>
  );
}

function Swatch({ color }: { color: string }) {
  return <span style={{ display: "inline-block", width: 14, height: 3, borderRadius: 2, background: color, flexShrink: 0 }} />;
}

const HEIGHT = 280;
const PAD = { top: 12, bottom: 28, left: 56 };
// Room at the right for each line's name and total, where the lines end.
const LABELS = 150;

type Line = { key: string; name: string; color: string; points: number[] };

// Each line's running total by day, on one dollar axis. A line's name and total sit where it ends while there is
// room for them, and the boxes above name every line. Hovering a day, or tabbing to it, draws a line down that day
// and lists each total on it.
function RunningChart({ days, lines, marks }: { days: string[]; lines: Line[]; marks: SizeMark[] }) {
  const { ref, width: measured } = useElementSize();
  const [hover, setHover] = useState<number | null>(null);
  const width = measured || 800;
  const labeled = width >= 560 && lines.length <= 4;
  const right = labeled ? LABELS : 16;
  const n = days.length;
  const plotW = Math.max(width - PAD.left - right, 10);
  const plotH = HEIGHT - PAD.top - PAD.bottom;
  const ticks = axisTicks(Math.max(0, ...lines.flatMap((line) => line.points)));
  const top = ticks[ticks.length - 1];
  const x = (i: number) => PAD.left + (n <= 1 ? plotW / 2 : (plotW * i) / (n - 1));
  const y = (v: number) => PAD.top + plotH - (Math.max(v, 0) / top) * plotH;
  const step = n <= 1 ? plotW : plotW / (n - 1);
  // About eight day labels, however many days.
  const every = Math.max(1, Math.ceil(n / 8));
  // Labels at the lines' ends, pushed apart so two lines that end close together keep both readable.
  const ends = lines.map((line) => ({ ...line, at: y(line.points[n - 1] ?? 0) })).sort((a, b) => a.at - b.at);
  for (let i = 1; i < ends.length; i++) ends[i].at = Math.max(ends[i].at, ends[i - 1].at + 15);
  const tipLeft = hover === null ? 0 : Math.min(Math.max(x(hover) + 12, 0), Math.max(width - 230, 0));
  const said = lines.map((line) => `${line.name} ${money(line.points[n - 1] ?? 0)}`).join(", ");
  return (
    <div>
      <div ref={ref} style={{ position: "relative" }} data-testid="harness-chart">
        <svg width={width} height={HEIGHT} role="img" aria-label={`Running total from ${days[0]} to ${days[n - 1]}: ${said}`}>
          {ticks.map((t) => (
            <g key={t}>
              <line x1={PAD.left} x2={PAD.left + plotW} y1={y(t)} y2={y(t)} stroke="var(--mantine-color-default-border)" strokeWidth={1} opacity={t === 0 ? 1 : 0.5} />
              <text x={PAD.left - 8} y={y(t) + 4} textAnchor="end" fontSize={11} fill="var(--mantine-color-dimmed)">
                {moneyTick(t, top)}
              </text>
            </g>
          ))}
          {days.map((day, i) =>
            i % every === 0 ? (
              <text key={day} x={x(i)} y={HEIGHT - 8} textAnchor="middle" fontSize={11} fill="var(--mantine-color-dimmed)">{bucketLabel(day, "day")}</text>
            ) : null,
          )}
          {hover !== null && <line x1={x(hover)} x2={x(hover)} y1={PAD.top} y2={PAD.top + plotH} stroke="var(--mantine-color-dimmed)" strokeWidth={1} />}
          {lines.map((line) =>
            n > 1 ? (
              <path
                key={line.key}
                d={line.points.map((v, i) => `${i ? "L" : "M"}${x(i)},${y(v)}`).join(" ")}
                fill="none"
                stroke={line.color}
                strokeWidth={2}
                strokeLinejoin="round"
                strokeLinecap="round"
                data-line={line.key}
              />
            ) : (
              <circle key={line.key} cx={x(0)} cy={y(line.points[0] ?? 0)} r={4} fill={line.color} data-line={line.key} />
            ),
          )}
          {hover !== null &&
            lines.map((line) => (
              <circle key={line.key} cx={x(hover)} cy={y(line.points[hover])} r={4.5} fill={line.color} stroke="var(--mantine-color-body)" strokeWidth={2} />
            ))}
          {labeled &&
            ends.map((line) => (
              <text key={line.key} x={PAD.left + plotW + 8} y={line.at + 4} fontSize={12} fill="var(--mantine-color-text)">
                <tspan fontWeight={600}>{money(line.points[n - 1] ?? 0)}</tspan> {line.name}
              </text>
            ))}
          {/* Each day's whole column is its hit target, wider than the lines. It reads its values as an image's name. */}
          {days.map((day, i) => (
            <rect
              key={day}
              x={Math.max(x(i) - step / 2, PAD.left)}
              y={PAD.top}
              width={Math.min(step, plotW)}
              height={plotH}
              fill="transparent"
              role="img"
              tabIndex={0}
              aria-label={`${bucketLabel(day, "day")}: ${lines.map((line) => `${line.name} ${money(line.points[i])}`).join(", ")}`}
              onPointerEnter={() => setHover(i)}
              onPointerLeave={() => setHover((now) => (now === i ? null : now))}
              onFocus={() => setHover(i)}
              onBlur={() => setHover(null)}
            />
          ))}
          {/* A day's point is its middle, so a change late in a day falls past its point. */}
          <SizeMarks
            marks={marks}
            x={(mark) => {
              const place = markPlace(mark.at, days, "day");
              if (place === null) return null;
              if (n <= 1) return PAD.left + plotW / 2;
              return Math.min(Math.max(PAD.left + step * (place - 0.5), PAD.left), PAD.left + plotW);
            }}
            top={PAD.top}
            bottom={PAD.top + plotH}
            width={width}
            right={PAD.left + plotW}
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
            <div style={{ color: "var(--mantine-color-dimmed)", marginBottom: 4 }}>Running total to {bucketLabel(days[hover], "day")}</div>
            {[...lines]
              .sort((a, b) => b.points[hover] - a.points[hover])
              .map((line) => (
                <div key={line.key} style={{ display: "flex", alignItems: "center", gap: 6, lineHeight: 1.6 }}>
                  <span style={{ width: 8, height: 8, borderRadius: 2, background: line.color, flexShrink: 0 }} />
                  <strong>{money(line.points[hover])}</strong>
                  <span style={{ color: "var(--mantine-color-dimmed)" }}>{line.name}</span>
                </div>
              ))}
          </div>
        )}
      </div>
      <ChartTable
        caption={`Running total from ${days[0]} to ${days[n - 1]}`}
        columns={["Day", "Harness", "Running total"]}
        named={1}
        rows={days.flatMap((day, i) => lines.map((line) => [timeCell(bucketLabel(day, "day"), day), cell(line.name), cell(money(line.points[i]), line.points[i])]))}
      />
    </div>
  );
}
