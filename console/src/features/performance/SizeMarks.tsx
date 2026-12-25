import type { SizeMark } from "./api";
import { dateTimeWithZone } from "../../display";

// A line on a cost chart at each change of the servers (GET /v1/costs `marks`, costs/machine.py), labeled at
// the top with what they are now and, on hover or focus, the change. The labels sit in rows above the lines, so no line
// runs through another mark's label. Both the Cost per day chart and the running total
// beside other harnesses draw them, so a jump in cost can be read against the change that caused it.

const DAY_MS = 24 * 60 * 60 * 1000;
// Below this width a label leaves out the task sandboxes.
const NARROW = 560;
// About how wide one character of an 11px label is, to keep two labels from overlapping.
const CHAR_PX = 6.2;
const ROW_PX = 14;

const HOUR_MS = 60 * 60 * 1000;

function bucketEnd(start: number, bucket: string): number {
  if (bucket === "hour") return start + HOUR_MS;
  if (bucket === "month") {
    const day = new Date(start);
    return Date.UTC(day.getUTCFullYear(), day.getUTCMonth() + 1, 1);
  }
  return start + (bucket === "week" ? 7 : 1) * DAY_MS;
}

// A bucket's start: a UTC day, or a full time for an hour.
const startOf = (bucket: string) => Date.parse(bucket.includes("T") ? bucket : `${bucket}T00:00:00Z`);

// Where a time falls among buckets that start on these UTC days: the bucket's index plus how far into it, so 2.5
// is halfway through the third. Null for a time outside them all.
export function markPlace(at: string, starts: string[], bucket: string): number | null {
  const t = Date.parse(at);
  for (let i = starts.length - 1; i >= 0; i--) {
    const start = startOf(starts[i]);
    if (t < start) continue;
    const end = i + 1 < starts.length ? startOf(starts[i + 1]) : bucketEnd(start, bucket);
    return t < end ? i + (t - start) / (end - start) : null;
  }
  return null;
}

export function SizeMarks({
  marks,
  x,
  top,
  bottom,
  width,
  right,
}: {
  marks: SizeMark[];
  // The mark's x on the chart, or null when its time is outside the chart's days.
  x: (mark: SizeMark) => number | null;
  top: number;
  bottom: number;
  width: number;
  // The plot's right edge, which a label stays inside.
  right: number;
}) {
  const narrow = width < NARROW;
  const placed = marks
    .map((mark) => ({ mark, at: x(mark), text: narrow ? (mark.short ?? mark.machine_type) : mark.label }))
    .filter((m): m is { mark: SizeMark; at: number; text: string } => m.at !== null);
  // Each label in the first row where it clears the labels before it.
  const rowEnds: number[] = [];
  const labeled = placed.map((m) => {
    const wide = m.text.length * CHAR_PX;
    const flip = m.at + 4 + wide > right;
    const from = flip ? m.at - 4 - wide : m.at + 4;
    let row = rowEnds.findIndex((end) => from > end + 6);
    if (row < 0) row = rowEnds.length;
    rowEnds[row] = from + wide;
    return { ...m, flip, row };
  });
  const lineTop = top + rowEnds.length * ROW_PX + 2;
  return (
    <g data-testid="size-marks">
      {labeled.map(({ mark, at, text, flip, row }) => {
        const said = `${dateTimeWithZone(mark.at)}: ${mark.change}`;
        return (
          <g key={mark.at} data-mark={mark.machine_type} role="img" tabIndex={0} aria-label={said} style={{ outline: "none" }}>
            <title>{said}</title>
            <line x1={at} x2={at} y1={lineTop} y2={bottom} stroke="var(--mantine-color-text)" strokeWidth={2} />
            <text
              x={flip ? at - 4 : at + 4}
              y={top + 10 + row * ROW_PX}
              textAnchor={flip ? "end" : "start"}
              fontSize={11}
              fill="var(--mantine-color-text)"
              stroke="var(--mantine-color-body)"
              strokeWidth={3}
              paintOrder="stroke"
            >
              {text}
            </text>
            {/* Wider than the line, so it is easy to point at. */}
            <line x1={at} x2={at} y1={lineTop} y2={bottom} stroke="transparent" strokeWidth={14} />
          </g>
        );
      })}
    </g>
  );
}
