import { Paper, Text } from "@mantine/core";
import type { SlotsNeeded, VmDemand, VmDemandDay } from "../../api";
import { cell, timeCell, type Cell } from "../../components/ChartTable";
import { SeriesChart, bucketLabel, countText } from "../../components/SeriesChart";
import { LabelTip } from "../../components/ui";
import { counted, number, percent } from "../../display";
import { SizeMarks, markPlace } from "../performance/SizeMarks";

// Each day's demand for sandboxes against the slots the VM had, drawn by the console's one chart (SeriesChart): a bar
// for a day's demand in its two parts, the slots the VM had as steps, the slots Muxxy sizes the VM for as a flat line,
// and a line at each change of the VM's size. The days the size is worked out from have their figure over them. A day
// with no record is shaded, so it never reads as a day that wanted nothing.

const ALIVE = "alive";
const WAITING = "waiting";
const NAMES: Record<string, string> = { [ALIVE]: "Running", [WAITING]: "Waiting" };
const COLORS: Record<string, string> = { [ALIVE]: "var(--series-1)", [WAITING]: "var(--series-2)" };
const MISSING = "Not recorded";
const SLOTS = "Task sandboxes the server can run";
const NEEDED = "Task sandboxes needed";

// The part of the rule a person cannot guess: one burst that runs past midnight counts once. Nothing where one day is
// enough.
export const nextDays = (demand: VmDemand): string => (demand.repeat_days > 1 ? " Two days next to each other count once." : "");

// The slots Muxxy sizes the VM for: the ones needed and the spare. A planner from before the spare serves none.
export const withSpare = (sized: SlotsNeeded): number => sized.slots_with_spare ?? sized.slots_needed;

// "15% spare", or nothing when the spare adds no sandbox.
export const spareSaid = (sized: SlotsNeeded): string => (withSpare(sized) > sized.slots_needed ? `${percent(sized.spare_percent)} spare` : "");

// A count in the table, or a dash where there is none.
const counts = (n: number | null): Cell => (n === null ? cell("–", null) : cell(number(n), n));

export function ScaleDemand({ demand }: { demand: VmDemand }) {
  const days = demand.days;
  const recorded = (value: (day: VmDemandDay) => number) => days.map((day) => (day.recorded ? value(day) : null));
  const buckets = days.map((day) => day.day);
  const minutes = counted(demand.minutes, "minute");
  const held = days.filter((day) => day.recorded);
  const spare = spareSaid(demand);
  return (
    <Paper withBorder p="md" data-testid="scale-demand">
      <Text fw={650} component="div" mb="xs">
        <LabelTip label="Demand per day" named="About Demand per day" info={`The most task sandboxes work wanted for ${minutes} in a row that day, running and waiting. A day runs from midnight to midnight UTC. ${NEEDED} is the most wanted on ${counted(demand.repeat_days, "day")}.${nextDays(demand)}${spare && ` The line adds ${spare}.`}`} />
      </Text>
      <SeriesChart
        buckets={buckets}
        bucket="day"
        series={[
          { key: ALIVE, values: recorded((day) => day.alive) },
          { key: WAITING, values: recorded((day) => day.waiting) },
        ]}
        look="bar"
        label={(key) => NAMES[key]}
        color={(key) => COLORS[key]}
        show={countText}
        title={() => `Task sandboxes work wanted per day, ${bucketLabel(buckets[0], "day")} to ${bucketLabel(buckets[buckets.length - 1], "day")}, at most ${number(Math.max(0, ...held.map((day) => day.demand)))}. ${number(demand.days_recorded)} of ${counted(days.length, "day")} recorded.`}
        caption="Task sandboxes work wanted per day"
        steps={{ label: SLOTS, values: days.map((day) => day.slots) }}
        guides={{ average: { label: spare ? `${NEEDED} with spare` : NEEDED, value: withSpare(demand) || null } }}
        named={Object.fromEntries(days.flatMap((day, i) => (demand.came_from.includes(day.day) ? [[i, `${bucketLabel(day.day, "day")}: ${number(day.demand)}`]] : [])))}
        missing={MISSING}
        nothing="None wanted"
        tip={(i) => <DayTip day={days[i]} minutes={minutes} />}
        numbers={{
          columns: ["Day", "Wanted", NAMES[ALIVE], NAMES[WAITING], SLOTS, "Minutes work waited"],
          rows: days.map((day) => [
            timeCell(bucketLabel(day.day, "day"), day.day),
            day.recorded ? counts(day.demand) : cell(MISSING, null),
            counts(day.recorded ? day.alive : null),
            counts(day.recorded ? day.waiting : null),
            counts(day.slots),
            counts(day.recorded ? day.waited_minutes : null),
          ]),
        }}
        overlay={(at, plot) => (
          <SizeMarks
            marks={demand.marks}
            x={(mark) => {
              const place = markPlace(mark.at, buckets, "day");
              return place === null ? null : at(place);
            }}
            top={plot.top}
            bottom={plot.bottom}
            width={plot.width}
            right={plot.right}
          />
        )}
        testId="scale-demand-chart"
        legendTestId="scale-demand-legend"
      />
    </Paper>
  );
}

// A day's figures, on hover or focus.
function DayTip({ day, minutes }: { day: VmDemandDay; minutes: string }) {
  return (
    <div data-testid="scale-demand-tip">
      <div style={{ color: "var(--mantine-color-dimmed)", marginBottom: 4 }}>{bucketLabel(day.day, "day")}</div>
      {!day.recorded ? (
        <div>{MISSING}</div>
      ) : day.demand === 0 ? (
        <div>No task sandbox wanted for {minutes} in a row</div>
      ) : (
        <>
          <div><strong>{number(day.demand)}</strong> wanted for {minutes}</div>
          {[ALIVE, WAITING].map((key) => (
            <div key={key} style={{ display: "flex", alignItems: "center", gap: 6, lineHeight: 1.6 }}>
              <span style={{ width: 8, height: 8, borderRadius: 2, background: COLORS[key], flexShrink: 0 }} />
              <strong>{number(key === ALIVE ? day.alive : day.waiting)}</strong>
              <span style={{ color: "var(--mantine-color-dimmed)" }}>{NAMES[key]}</span>
            </div>
          ))}
        </>
      )}
      {day.slots !== null && <div><strong>{number(day.slots)}</strong> {day.slots === 1 ? "task sandbox" : "task sandboxes"} the server can run</div>}
      {day.recorded && <div>{day.waited_minutes ? `Work waited in ${counted(day.waited_minutes, "minute")}` : "No work waited"}</div>}
    </div>
  );
}
