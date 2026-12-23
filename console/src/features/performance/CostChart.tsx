import { SeriesChart, bucketLabel, seriesColor } from "../../components/SeriesChart";
import type { Costs } from "./api";
import { SizeMarks, markPlace } from "./SizeMarks";
import { dateRange, money, moneyTick } from "../../display";

// Cost over time, drawn by the console's one chart (SeriesChart): stacked areas (the default), stacked columns or a
// table, picked by the buttons under it, and the browser keeps the pick. The legend's chips hide a series, and the
// trend line follows the series shown. The Day view's areas follow the server's hourly line where it gives one: at
// each hour, what the 24 hours up to it cost, so the line moves through the day and still meets each day's figure at
// the day's column. A line marks each change of the VM's size. each: what the cost is broken down by, such as Model.

const HOUR_MS = 60 * 60 * 1000;
const DAY_MS = 24 * HOUR_MS;
const VIEW_KEY = "mh:cost-chart-view";

export function CostChart({ costs, order, each, label, hide }: { costs: Costs; order: string[]; each: string; label: (key: string) => string; hide: { hidden: string[]; onChange: (hidden: string[]) => void } }) {
  const line = costs.bucket === "day" ? costs.hourly : null;
  const startMs = Date.parse(`${costs.from}T00:00:00Z`);
  // Where an hour of the line falls, in days from the first day's left edge: its end, less half a day, so the last
  // hour of a day (its whole day's cost) sits on that day's column.
  const detail = line
    ? { at: line.hours.map((h) => (Date.parse(h) + HOUR_MS - startMs) / DAY_MS - 0.5), series: line.series.map((s) => ({ key: s.key, values: s.usd })) }
    : null;
  const span = `Cost per ${costs.bucket} from ${dateRange(costs.from, costs.to)}`;
  // With every series shown the trend is the server's (series.trend), so every client draws the same line; with one
  // hidden the chart fits it again through the totals of the rest.
  const trend = costs.series.some((s) => hide.hidden.includes(s.key)) ? undefined : costs.trend;
  return (
    <SeriesChart
      buckets={costs.buckets}
      bucket={costs.bucket}
      series={costs.series.map((s) => ({ key: s.key, values: s.usd }))}
      look="area"
      looks={{ key: VIEW_KEY, offered: ["area", "bar", "table"] }}
      label={label}
      color={(key) => seriesColor(key, order)}
      show={money}
      tick={moneyTick}
      title={(totals) => {
        const total = totals.reduce((all, t) => all + t, 0);
        const last = totals.length - 1;
        return `${span}, ${money(total)} in all${last < 0 ? "" : `, latest ${costs.bucket} ${bucketLabel(costs.buckets[last], costs.bucket)} ${money(totals[last])}`}`;
      }}
      caption={span}
      guides={{ trend: { label: "Trend", value: trend } }}
      hide={hide}
      detail={detail}
      nothing="Nothing spent"
      numbers={{ each, figure: "Cost" }}
      overlay={(at, plot) => (
        <SizeMarks
          marks={costs.marks ?? []}
          x={(mark) => {
            const place = markPlace(mark.at, costs.buckets, costs.bucket);
            return place === null ? null : at(place);
          }}
          top={plot.top}
          bottom={plot.bottom}
          width={plot.width}
          right={plot.right}
        />
      )}
      testId="cost-chart"
      legendTestId="cost-legend"
    />
  );
}
