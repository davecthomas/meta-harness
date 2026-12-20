import { fireEvent, render, screen, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { useState } from "react";
import { expect, test } from "vitest";
import { theme } from "../theme";
import { SeriesChart, averageOf, countText, longDay, medianOf, perBucket, summed, trendOf, type ChartSeries } from "./SeriesChart";

test("the trend is the least-squares line through the values, a gap left out of the fit", () => {
  expect(trendOf([1, 2, 3])).toEqual({ start: 1, end: 3 });
  expect(trendOf([3, 0, 3])).toEqual({ start: 2, end: 2 });
  // The line still spans every bucket, the gap included.
  expect(trendOf([2, null, 6])).toEqual({ start: 2, end: 6 });
  expect(trendOf([5])).toBeNull();
  expect(trendOf([null, 4, null])).toBeNull();
});

test("the average and the median leave out a bucket with no value", () => {
  expect(averageOf([1, 2, null, 6])).toBe(3);
  expect(medianOf([5, 1, null, 3])).toBe(3);
  expect(medianOf([4, 1, 3, 2])).toBe(2.5);
  expect(averageOf([null])).toBeNull();
  expect(medianOf([])).toBeNull();
});

test("one series adds up the others in each bucket, a gap counted as none", () => {
  expect(summed("all", [{ key: "a", values: [1, null, 0.25] }, { key: "b", values: [2, 3] }], 3)).toEqual({ key: "all", values: [3, 3, 0.25] });
  expect(summed("all", [], 2)).toEqual({ key: "all", values: [0, 0] });
});

test("a chart of a figure per bucket names its guides by the bucket, and writes a count and the first day plainly", () => {
  expect(perBucket("week")).toEqual({ average: { label: "Average per week" }, median: { label: "Median per week" }, trend: { label: "Trend" } });
  expect([countText(3), countText(2.25)]).toEqual(["3", "2.3"]);
  expect(longDay("2026-11-28")).toBe("Nov 28, 2026");
});

const SERIES: ChartSeries[] = [
  { key: "a", values: [4, 0, 0] },
  { key: "b", values: [0, 0, 4] },
];

// A chart whose chips the page holds, as a page keeps its hidden series.
function Chart({ guides }: { guides?: Parameters<typeof SeriesChart>[0]["guides"] }) {
  const [hidden, setHidden] = useState<string[]>([]);
  return (
    <SeriesChart
      buckets={["2026-11-28", "2026-11-29", "2026-11-30"]}
      bucket="day"
      series={SERIES}
      look="bar"
      label={(key) => key.toUpperCase()}
      color={() => "var(--series-1)"}
      show={String}
      title={(totals) => `Counts, ${totals.join(" ")}`}
      caption="Counts"
      guides={guides}
      hide={{ hidden, onChange: setHidden }}
      testId="chart"
      legendTestId="legend"
    />
  );
}

const level = (guide: string) => Number(screen.getByTestId("chart").querySelector(`[data-guide="${guide}"]`)!.getAttribute("y1"));

test("a guide the page leaves out is worked out from the series shown, and one it gives is drawn as given", () => {
  render(<MantineProvider theme={theme}><Chart guides={{ average: { label: "Average" }, median: { label: "Median", value: 4 } }} /></MantineProvider>);
  expect(screen.getByTestId("chart").getAttribute("aria-label")).toBe("Counts, 4 0 4");
  const averageWithBoth = level("average");
  const median = level("median");
  fireEvent.click(within(screen.getByTestId("legend")).getByRole("button", { name: "B" }));
  expect(screen.getByTestId("chart").getAttribute("aria-label")).toBe("Counts, 4 0 0");
  // The average halves with B hidden; the page's own median stays at 4, the axis's top, where it was.
  expect(level("average")).toBeGreaterThan(averageWithBoth);
  expect(level("median")).toBe(median);
});

test("with every series hidden it says how to show them, and keeps the legend", () => {
  render(<MantineProvider theme={theme}><Chart /></MantineProvider>);
  const legend = screen.getByTestId("legend");
  fireEvent.click(within(legend).getByRole("button", { name: "A" }));
  fireEvent.click(within(screen.getByTestId("legend")).getByRole("button", { name: "B" }));
  expect(screen.queryByTestId("chart")).toBeNull();
  expect(screen.getByText("Every series is hidden. Press Show all to see them.")).toBeTruthy();
  fireEvent.click(within(screen.getByTestId("legend")).getByRole("button", { name: "Show all" }));
  expect(screen.getByTestId("chart")).toBeTruthy();
});
