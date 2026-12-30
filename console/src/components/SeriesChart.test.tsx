import { fireEvent, render, screen, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { useState } from "react";
import { expect, test } from "vitest";
import { theme } from "../theme";
import { SeriesChart, averageOf, countText, medianOf, perBucket, summed, trendOf, type ChartSeries } from "./SeriesChart";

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
});

const SERIES: ChartSeries[] = [
  { key: "a", values: [4, 0, 0] },
  { key: "b", values: [0, 0, 4] },
];

// A chart whose chips the page holds, as a page keeps its hidden series.
function Chart({ guides, series = SERIES, look = "bar" }: { guides?: Parameters<typeof SeriesChart>[0]["guides"]; series?: ChartSeries[]; look?: "bar" | "line" }) {
  const [hidden, setHidden] = useState<string[]>([]);
  return (
    <SeriesChart
      buckets={["2026-11-28", "2026-11-29", "2026-11-30"]}
      bucket="day"
      series={series}
      look={look}
      label={(key) => key.toUpperCase()}
      color={() => "var(--series-1)"}
      show={String}
      title={(totals) => `Counts, ${totals.join(" ")}`}
      caption="Counts"
      guides={guides}
      numbers={{ each: "Team", figure: "Count" }}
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

test("Hide all leaves only the names, so one press shows a single series, and the table comes back open and sorted as it was", () => {
  render(<MantineProvider theme={theme}><Chart series={[{ key: "a", values: [4, 0, 1] }, { key: "b", values: [0, 0, 4] }, { key: "c", values: [0, 0, 2] }]} /></MantineProvider>);
  const legend = () => within(screen.getByTestId("legend"));
  const press = (name: string) => fireEvent.click(legend().getByRole("button", { name }));
  const off = (name: string) => (legend().getByRole("button", { name }) as HTMLButtonElement).disabled;
  const teams = () => screen.getAllByRole("row").slice(1).map((row) => [...row.children].slice(0, 2).map((c) => c.textContent).join(" "));
  expect([off("Show all"), off("Hide all")]).toEqual([true, false]);
  fireEvent.click(screen.getByRole("button", { name: "Show as a table" }));
  fireEvent.click(screen.getByRole("button", { name: "Count" }));
  expect(teams()).toEqual(["Nov 30 B", "Nov 30 C", "Nov 30 A", "Nov 28 A"]);

  press("Hide all");
  expect([off("Show all"), off("Hide all")]).toEqual([false, true]);
  expect(screen.queryByTestId("chart")).toBeNull();
  expect(screen.queryByRole("table")).toBeNull();
  press("B");
  expect(screen.getByTestId("chart").getAttribute("aria-label")).toBe("Counts, 0 0 4");
  expect([off("Show all"), off("Hide all")]).toEqual([false, false]);
  press("Show all");
  expect(teams()).toEqual(["Nov 30 B", "Nov 30 C", "Nov 30 A", "Nov 28 A"]);
});

test("a chart draws its levels as steps, names the buckets it is given, and shades one with no record", () => {
  render(
    <MantineProvider theme={theme}>
      <SeriesChart
        buckets={["2026-11-28", "2026-11-29", "2026-11-30"]}
        bucket="day"
        series={[{ key: "a", values: [null, 0, 4] }, { key: "b", values: [null, 0, 2] }]}
        look="bar"
        label={(key) => key.toUpperCase()}
        color={() => "var(--series-1)"}
        show={String}
        title={() => "Counts"}
        caption="Counts"
        steps={{ label: "Room", values: [3, 3, null] }}
        named={{ 2: "Nov 30: 6" }}
        missing="Not recorded"
        numbers={{ each: "Team", figure: "Count" }}
        testId="chart"
        legendTestId="legend"
      />
    </MantineProvider>,
  );
  const chart = screen.getByTestId("chart");
  expect([...chart.querySelectorAll("[data-missing]")].map((r) => r.getAttribute("data-missing"))).toEqual(["2026-11-28"]);
  expect(chart.querySelector('[data-named="2026-11-30"]')?.textContent).toBe("Nov 30: 6");
  // One stretch across the two days with a level, and nothing on the day with none.
  const steps = screen.getByTestId("chart-steps").getAttribute("d") ?? "";
  expect(steps.match(/M/g)).toHaveLength(1);
  expect(steps.match(/L/g)).toHaveLength(3);
  expect(screen.getByTestId("legend").textContent).toBe("ABNot recordedRoom");
  expect(within(chart).getByRole("img", { name: "Nov 28: Not recorded, Room 3" })).toBeTruthy();
  expect(within(chart).getByRole("img", { name: "Nov 29: 0, Room 3" })).toBeTruthy();
  expect(within(chart).getByRole("img", { name: "Nov 30: 6" })).toBeTruthy();
});

const table = () => {
  fireEvent.click(screen.getByRole("button", { name: "Show as a table" }));
  return within(screen.getByRole("table", { name: "Counts" })).getAllByRole("row").map((row) => [...row.children].map((c) => c.textContent).join(" | "));
};

test("the table names each series in a column of its own, never as a column for each, and leaves out a bucket it had nothing in", () => {
  render(<MantineProvider theme={theme}><Chart series={[{ key: "a", values: [4, 0, 1] }, { key: "b", values: [0, 0, 4] }]} /></MantineProvider>);
  expect(table()).toEqual(["Day | Team | Count | Total that day", "Nov 30 | A | 1 | 5", "Nov 30 | B | 4 | 5", "Nov 28 | A | 4 | 4"]);
});

test("one series alone has a row for every bucket and no column to name it", () => {
  render(<MantineProvider theme={theme}><Chart series={[{ key: "a", values: [4, 0, 1] }]} /></MantineProvider>);
  expect(table()).toEqual(["Day | Count", "Nov 30 | 1", "Nov 29 | 0", "Nov 28 | 4"]);
});

test("a line's values have no total, a zero among them is a row and a bucket with no value is not", () => {
  render(<MantineProvider theme={theme}><Chart look="line" series={[{ key: "a", values: [null, 0, 1] }, { key: "b", values: [2, null, null] }]} /></MantineProvider>);
  expect(table()).toEqual(["Day | Team | Count", "Nov 30 | A | 1", "Nov 29 | A | 0", "Nov 28 | B | 2"]);
});

test("the legend says None of a series that is zero throughout, and not of one with no record", () => {
  render(<MantineProvider theme={theme}><Chart series={[...SERIES, { key: "c", values: [0, 0, 0] }, { key: "d", values: [null, null, null] }]} /></MantineProvider>);
  expect(within(screen.getByTestId("legend")).getAllByRole("button").filter((b) => b.hasAttribute("aria-pressed")).map((b) => b.textContent)).toEqual(["A", "B", "C: None", "D"]);
});
