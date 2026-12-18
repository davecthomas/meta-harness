// Created by the meta-harness in run t-9114e789cdab:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { Box, Stack, Text, Tooltip } from "@mantine/core";
import type { ActivityDay } from "./api";

// The counts a day holds, each with the sentence a popup gives it.
export const COUNT_LINES = [
  { key: "pushes", label: "Pushes" },
  { key: "opened", label: "Pull requests opened" },
  { key: "merged", label: "Merged" },
  { key: "closed", label: "Closed without merging" },
  { key: "reviews", label: "Code reviews" },
  { key: "goals_met", label: "Goals met" },
] as const;

// GitHub's contribution graph greens: a higher level stands out more from the background, so it is a brighter
// green on the dark theme and a deeper one on the light theme.
const GREENS = [
  ":root, :root[data-mantine-color-scheme=light] { --day-0: #ebedf0; --day-1: #9be9a8; }",
  ":root, :root[data-mantine-color-scheme=light] { --day-2: #40c463; --day-3: #30a14e; --day-4: #216e39; }",
  ":root[data-mantine-color-scheme=dark] { --day-0: #2d333b; --day-1: #0e4429; }",
  ":root[data-mantine-color-scheme=dark] { --day-2: #006d32; --day-3: #26a641; --day-4: #39d353; }",
].join("\n");
const CELL = 12;
const GAP = 3;
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

const key = (d: Date): string =>
  `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
const sum = (day: ActivityDay | undefined): number => (day ? COUNT_LINES.reduce((n, c) => n + day[c.key], 0) : 0);
// 0 for a day with nothing, and 1 to 4 by how it compares with the busiest day.
export const levelOf = (count: number, busiest: number): number => (count > 0 && busiest > 0 ? Math.ceil((4 * count) / busiest) : 0);
const long = (d: Date): string => d.toLocaleDateString("en-US", { weekday: "long", year: "numeric", month: "long", day: "numeric" });

function Popup({ date, day }: { date: Date; day: ActivityDay | undefined }) {
  const lines = COUNT_LINES.filter((c) => day && day[c.key] > 0);
  if (!lines.length) return <Text size="xs">No activity on {long(date)}</Text>;
  return (
    <Stack gap={2}>
      <Text size="xs" fw={600}>{long(date)}</Text>
      {lines.map((c) => <Text key={c.key} size="xs">{c.label}: {day![c.key]}</Text>)}
    </Stack>
  );
}

// One calendar year, a column for each week from Sunday (up to 53, from the week holding January 1) and a row for
// each weekday. A day after today or outside the year has no cell. Each day is shaded by its count against the
// repo's busiest day. A day opens a popup of its counts on hover or focus. The grid scrolls sideways in its box.
export function DayGrid({ days, year, today }: { days: ActivityDay[]; year: number; today: Date }) {
  const byDate = new Map(days.map((d) => [d.date, d]));
  const end = new Date(Math.min(new Date(year, 11, 31).getTime(), new Date(today.getFullYear(), today.getMonth(), today.getDate()).getTime()));
  const window = Math.max(0, Math.round((end.getTime() - new Date(year, 0, 1).getTime()) / 86_400_000) + 1);
  const dates = Array.from({ length: window }, (_, i) => new Date(year, 0, 1 + i));
  const busiest = Math.max(0, ...dates.map((d) => sum(byDate.get(key(d)))));
  const offset = new Date(year, 0, 1).getDay();
  const weeks = Math.ceil((offset + window) / 7);
  // A month is named over the week that holds its first day, and January over the first week. The first name is
  // left out when the next one would sit on top of it.
  const starts = dates.flatMap((d, i) => (i === 0 || d.getDate() === 1 ? [{ week: Math.floor((offset + i) / 7), name: MONTHS[d.getMonth()] }] : []));
  const names = starts.filter((m, i) => i > 0 || !starts[1] || starts[1].week - m.week >= 2);
  return (
    <Box data-testid="day-grid" style={{ overflowX: "auto" }}>
      <style>{GREENS}</style>
      <Box style={{ display: "grid", gridTemplateColumns: `auto repeat(${weeks}, ${CELL}px)`, gridTemplateRows: `14px repeat(7, ${CELL}px)`, gap: GAP, width: "max-content" }}>
        {names.map((m) => (
          <Text key={`${m.week}-${m.name}`} size="xs" c="dimmed" style={{ gridRow: 1, gridColumn: m.week + 2, whiteSpace: "nowrap", lineHeight: "14px" }}>{m.name}</Text>
        ))}
        {[1, 3, 5].map((row) => (
          <Text key={row} size="xs" c="dimmed" style={{ gridRow: row + 2, gridColumn: 1, lineHeight: `${CELL}px`, paddingRight: 4 }}>{["Mon", "Wed", "Fri"][(row - 1) / 2]}</Text>
        ))}
        {dates.map((d, i) => {
          const day = byDate.get(key(d));
          const count = sum(day);
          const level = levelOf(count, busiest);
          return (
            <Tooltip key={key(d)} label={<Popup date={d} day={day} />} withArrow events={{ hover: true, focus: true, touch: true }}>
              <Box
                tabIndex={0}
                role="img"
                aria-label={`${long(d)}: ${count} ${count === 1 ? "action" : "actions"}`}
                data-testid={`day-${key(d)}`}
                data-level={level}
                style={{ gridRow: ((offset + i) % 7) + 2, gridColumn: Math.floor((offset + i) / 7) + 2, width: CELL, height: CELL, borderRadius: 2, background: `var(--day-${level})` }}
              />
            </Tooltip>
          );
        })}
      </Box>
      <Box style={{ display: "flex", alignItems: "center", gap: GAP, marginTop: 8 }} data-testid="day-key">
        <Text size="xs" c="dimmed" mr={4}>Less</Text>
        {[0, 1, 2, 3, 4].map((l) => <Box key={l} w={CELL} h={CELL} style={{ borderRadius: 2, background: `var(--day-${l})` }} />)}
        <Text size="xs" c="dimmed" ml={4}>More</Text>
      </Box>
    </Box>
  );
}
