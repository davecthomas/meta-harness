import { fireEvent, render, screen, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import type { Board } from "./api";
import { BoardChart, RankCard, along, decades } from "./Leaderboard";

const BOARD: Board = {
  metric: "dollar-hours per successful task",
  rank: 3,
  of: 4,
  multiple_of_best: 15.62,
  tasks: 14,
  rows: [
    { rank: 1, harness: "cursor", model: "fast", skills: "none", value: 0.16, muxxy: false },
    { rank: 2, harness: "pi", model: "opus", skills: "small", value: 1.88, muxxy: false },
    { rank: 3, harness: "Muxxy", model: "", skills: "", value: 2.5, muxxy: true },
    { rank: 4, harness: "claude", model: "opus", skills: "heavy", value: 596.82, muxxy: false },
  ],
};

const show = (ui: React.ReactElement) => render(<MantineProvider theme={theme}>{ui}</MantineProvider>);

test("the rank is a big number, and the board opens with Muxxy in its place among the others", async () => {
  show(<RankCard board={BOARD} />);

  const card = screen.getByTestId("board-rank");
  expect(card.textContent).toContain("3 of 4");
  expect(card.textContent).toContain("2.50, 16 times the cheapest");
  fireEvent.click(within(card).getByRole("button", { name: "Show the leaderboard" }));

  const table = await screen.findByTestId("board-table");
  const rows = within(table).getAllByRole("row").slice(1).map((r) => r.textContent);
  // Each pair says the skills it ran with, in words a reader knows: two rows of one harness and model differ by them.
  expect(rows).toEqual(["1cursor · fast · no skills0.16", "2pi · opus · small1.88", "3Muxxy2.50", "4claude · opus · Heavy597"]);
  expect(within(table).getByTestId("board-row-muxxy").textContent).toBe("3Muxxy2.50");
  // Muxxy's row, and no other, carries its mark, sized to the row's text.
  const marks = within(table).getAllByTestId("board-logo");
  expect(marks).toHaveLength(1);
  expect(within(table).getByTestId("board-row-muxxy").contains(marks[0])).toBe(true);
  expect(marks[0].getAttribute("height")).toBe("20");
  // The small symbol, built with a cyan rim that shows at the height of text on a dark background.
  expect(marks[0].getAttribute("src")).toContain("muxxy-symbol-small.svg");
  // No fine print under the board: the rows and the figures are the whole of it.
  expect(screen.queryByTestId("board-candid")).toBeNull();
  expect(screen.queryByText("Lower is better.")).toBeNull();
});

test("the chart is logarithmic, so a figure a thousand times another still fits on one line", () => {
  const ticks = decades(BOARD.rows.map((r) => r.value));
  expect(ticks).toEqual([0.1, 1, 10, 100, 1000]);
  // Equal steps are equal multiples: 1 is a quarter of the way from 0.1 to 1,000, and 100 three quarters.
  expect(along(1, ticks)).toBeCloseTo(0.25);
  expect(along(100, ticks)).toBeCloseTo(0.75);
  expect(along(0.16, ticks)).toBeLessThan(along(2.5, ticks));

  show(<BoardChart board={BOARD} />);
  const chart = screen.getByTestId("board-chart");
  expect(within(chart).getAllByRole("listitem")).toHaveLength(4);
  expect(within(chart).getByTestId("board-bar-muxxy").textContent).toContain("Muxxy");
  expect(chart.textContent).not.toContain("Lower is better");
  // The note sits in the chart, outside the hidden tick row, right after it.
  const note = within(chart).getByTestId("board-scale-note");
  expect(note.textContent).toBe("Logarithmic scale");
  expect(note.closest("[aria-hidden]")).toBeNull();
  expect(note.previousElementSibling?.getAttribute("aria-hidden")).toBe("true");
});

test("with no figure to place, the rank says so and the board is still the measured pairs", () => {
  show(<RankCard board={{ ...BOARD, rank: null, of: 3, multiple_of_best: null, tasks: 0, rows: BOARD.rows.filter((r) => !r.muxxy) }} />);
  expect(screen.getByTestId("board-rank").textContent).toContain("No task finished in this range, so there is nothing to rank");
});

test("for a person who sees only their own goals, Muxxy's row says the figure is of their goals", async () => {
  show(<><RankCard board={BOARD} own /><BoardChart board={BOARD} own /></>);
  expect(screen.getByTestId("board-bar-muxxy").textContent).toBe("Muxxy on your goals2.50");
  fireEvent.click(screen.getByRole("button", { name: "Show the leaderboard" }));
  expect((await screen.findByTestId("board-row-muxxy")).textContent).toBe("3Muxxy on your goals2.50");
});

test("for a person who sees only their own goals, no figure to place says none of their tasks finished", () => {
  show(<RankCard board={{ ...BOARD, rank: null, of: 3, multiple_of_best: null, tasks: 0, rows: BOARD.rows.filter((r) => !r.muxxy) }} own />);
  expect(screen.getByTestId("board-rank").textContent).toContain("None of your tasks finished in this range, so there is nothing to rank");
});

afterEach(() => vi.unstubAllGlobals());

test("at phone width every model name shows in full above its bar", () => {
  vi.stubGlobal("matchMedia", (query: string) => ({ matches: query.includes("max-width"), media: query, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} }));
  show(<BoardChart board={BOARD} />);
  const rows = screen.getAllByRole("listitem");
  expect(rows.map((r) => r.firstElementChild?.textContent)).toEqual(["cursor · fast · no skills", "pi · opus · small", "Muxxy", "claude · opus · Heavy"]);
  // No name is clamped to one line, and each sits above the row that holds its bar.
  for (const row of rows) expect(row.querySelector("[data-line-clamp]")).toBeNull();
});
