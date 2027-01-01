import { useState } from "react";
import { useMediaQuery } from "@mantine/hooks";
import { Anchor, Card, Group, Modal, Stack, Table, Text } from "@mantine/core";
import symbol from "../../brand/muxxy-symbol-small.svg";
import type { Board, BoardRow } from "./api";
import { cssPercent, dollarHours, number } from "../../display";
import { StatTile, type Heading } from "../../components/StatTile";
import { rateInfo } from "./MetricChart";

// Where Muxxy's dollar-hours per successful task stands among measured harness and model pairs: its rank as a
// big number, the whole board in a dialog with Muxxy in its place, and every figure on one line, on a
// logarithmic scale, since they span from under 1 to several hundred. Lower is better. own: the figure is over
// the person's own goals alone (the costs answer's scope), so Muxxy's row says so.

// What a row's skills are called: a reader does not know the skill packages by name.
const SKILLS: Record<string, string> = { none: "no skills", small: "small", heavy: "Heavy" };
const nameOf = (row: BoardRow, own: boolean) =>
  row.muxxy ? (own ? "Muxxy on your goals" : "Muxxy") : [row.harness, row.model, SKILLS[row.skills ?? ""]].filter(Boolean).join(" · ");

// The row that is Muxxy has its mark beside the name, at the height of the text, so a glance finds it.
function Name({ row, size, own }: { row: BoardRow; size: number; own: boolean }) {
  if (!row.muxxy) return <>{nameOf(row, own)}</>;
  return (
    <span style={{ display: "inline-flex", alignItems: "center", gap: 6, verticalAlign: "middle" }}>
      <img src={symbol} alt="" height={size} data-testid="board-logo" style={{ display: "block" }} />
      {nameOf(row, own)}
    </span>
  );
}

// The decades the scale's ticks sit on, from the one at or under the smallest figure to the one at or over the largest.
export function decades(values: number[]): number[] {
  const low = Math.floor(Math.log10(Math.min(...values)));
  const high = Math.ceil(Math.log10(Math.max(...values)));
  return Array.from({ length: Math.max(1, high - low) + 1 }, (_, i) => 10 ** (low + i));
}

// How far along the scale a figure sits, from 0 to 1: equal steps are equal multiples.
export function along(value: number, ticks: number[]): number {
  const low = Math.log10(ticks[0]);
  const high = Math.log10(ticks[ticks.length - 1]);
  return Math.min(1, Math.max(0, (Math.log10(value) - low) / (high - low)));
}

export function BoardChart({ board, own = false }: { board: Board; own?: boolean }) {
  // Below the sm breakpoint a name goes above its bar and wraps, so it shows in full.
  const phone = useMediaQuery("(max-width: 47.99em)") ?? false;
  if (board.rows.length === 0) return null;
  const ticks = decades(board.rows.map((r) => r.value));
  const side = phone ? 0 : 210;
  return (
    <Card withBorder padding="lg" mb="lg" data-testid="board-chart">
      <Group justify="space-between" align="baseline" wrap="wrap" gap="xs" mb="sm">
        <Text size="xs" c="dimmed" tt="uppercase" fw={600}>Harness Efficiency Leaderboard · dollar-hours per successful task</Text>
      </Group>
      <Stack gap={4} role="list" aria-label="Dollar-hours per successful task, cheapest first">
        {board.rows.map((row) => {
          const name = (
            <Text size="xs" w={phone ? undefined : 210} ta={phone ? "left" : "right"} fw={row.muxxy ? 700 : 400} c={row.muxxy ? undefined : "dimmed"} lineClamp={phone ? undefined : 1} style={{ flex: "none" }}>
              <Name row={row} size={14} own={own} />
            </Text>
          );
          return (
            <Stack key={`${row.rank}`} gap={2} role="listitem" data-testid={row.muxxy ? "board-bar-muxxy" : "board-bar"}>
              {phone && name}
              <Group gap="sm" wrap="nowrap">
                {!phone && name}
                <div style={{ position: "relative", flex: 1, height: 16, borderLeft: "1px solid var(--mantine-color-default-border)" }}>
                  {ticks.slice(1).map((tick) => (
                    <div key={tick} aria-hidden style={{ position: "absolute", left: cssPercent(along(tick, ticks) * 100), top: 0, bottom: 0, borderLeft: "1px dashed var(--mantine-color-default-border)" }} />
                  ))}
                  <div
                    style={{
                      position: "absolute", left: 0, top: 3, height: 10, borderRadius: 2,
                      width: `max(3px, ${cssPercent(along(row.value, ticks) * 100)})`,
                      background: row.muxxy ? "var(--mantine-color-violet-5)" : "var(--mantine-color-gray-6)",
                    }}
                  />
                </div>
                <Text size="xs" w={52} fw={row.muxxy ? 700 : 400} style={{ flex: "none", fontVariantNumeric: "tabular-nums" }}>{dollarHours(row.value)}</Text>
              </Group>
            </Stack>
          );
        })}
        <Group gap="sm" wrap="nowrap" aria-hidden>
          <div style={{ width: side, flex: "none" }} />
          <div style={{ position: "relative", flex: 1, height: 16 }}>
            {ticks.map((tick) => (
              <Text key={tick} size="xs" c="dimmed" style={{ position: "absolute", left: cssPercent(along(tick, ticks) * 100), transform: "translateX(-50%)" }}>
                {number(tick)}
              </Text>
            ))}
          </div>
          <div style={{ width: 52, flex: "none" }} />
        </Group>
        <Text size="xs" c="dimmed" data-testid="board-scale-note" style={{ marginLeft: phone ? 0 : 222 }}>
          Logarithmic scale
        </Text>
      </Stack>
    </Card>
  );
}

// How the rank is worked out, and its rate, for its "i".
const RANK_INFO =
  "Muxxy puts its average dollar-hours in a list with the coding tools and models on the leaderboard, cheapest first. " +
  "The rank is its place in that list, so 1 is the cheapest.";

// The rank, large, with the board one press away. rate: the places it gains each day or week, so a move toward first
// place rises and is good. The tile has no chart, so only its link opens anything.
export function RankCard({ board, own = false, rate }: { board: Board; own?: boolean; rate?: Heading }) {
  const [open, setOpen] = useState(false);
  const mine = board.rows.find((r) => r.muxxy);
  if (board.rows.length === 0) return null;
  const per = rate?.per === "week" ? "week" : "day";
  return (
    <>
      <StatTile
        data-testid="board-rank"
        label="Rank on dollar-hours"
        value={board.rank === null ? "none" : `${number(board.rank)} of ${number(board.of)}`}
        rate={rate && { show: (places) => `${number(places, 1)} places`, ...rate, good: "up" }}
        info={`${RANK_INFO} ${rateInfo(per, "rank")} Rising means moving toward 1.`}
        note={
          <>
            {mine && board.multiple_of_best !== null
              ? board.rank === 1
                ? `The cheapest, at ${dollarHours(mine.value)}`
                : `${dollarHours(mine.value)}, ${number(board.multiple_of_best, board.multiple_of_best >= 10 ? 0 : 1)} times the cheapest`
              : own
                ? "None of your tasks finished in this range, so there is nothing to rank"
                : "No task finished in this range, so there is nothing to rank"}
            {" · "}
            <Anchor component="button" type="button" size="xs" onClick={() => setOpen(true)}>Show the leaderboard</Anchor>
          </>
        }
      />
      <Modal opened={open} onClose={() => setOpen(false)} title="Harness Efficiency Leaderboard" size="lg">
        <Stack gap="sm">
          <Table striped withTableBorder data-testid="board-table">
            <Table.Thead>
              <Table.Tr>
                <Table.Th w={60}>Rank</Table.Th>
                <Table.Th>Harness, model and skills</Table.Th>
                <Table.Th ta="right">Dollar-hours</Table.Th>
              </Table.Tr>
            </Table.Thead>
            <Table.Tbody>
              {board.rows.map((row) => (
                <Table.Tr key={row.rank} data-testid={row.muxxy ? "board-row-muxxy" : "board-row"} style={row.muxxy ? { background: "var(--mantine-color-violet-light)" } : undefined}>
                  <Table.Td fw={row.muxxy ? 700 : 400}>{row.rank}</Table.Td>
                  <Table.Td fw={row.muxxy ? 700 : 400}><Name row={row} size={20} own={own} /></Table.Td>
                  <Table.Td ta="right" fw={row.muxxy ? 700 : 400} style={{ fontVariantNumeric: "tabular-nums" }}>{dollarHours(row.value)}</Table.Td>
                </Table.Tr>
              ))}
            </Table.Tbody>
          </Table>
        </Stack>
      </Modal>
    </>
  );
}
