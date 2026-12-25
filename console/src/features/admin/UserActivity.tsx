import { useState } from "react";
import { Box, Center, Loader, NativeSelect, Paper, Text } from "@mantine/core";
import { api, type ActivityFigure, type UserFigures } from "../../api";
import { useData } from "../../data";
import { ReadFailed } from "../../components/ReadFailed";
import { cell, timeCell, type Numbers } from "../../components/ChartTable";
import { BUCKET_COLUMN, SeriesChart, bucketLabel, countText, perBucket, seriesColor, summed, type ChartSeries } from "../../components/SeriesChart";
import { StatGrid, StatTile } from "../../components/StatTile";
import { date, money, moneyTick, number } from "../../display";
import { TrustChart } from "./TrustChart";

// The views of a figure: all users as one series, one series for each user, or one for each goal type.
const ALL = "all";
const BY_USER = "user";
const BY_TYPE = "type";
// The figure that is no count of work: the Muxxy devs' trust scores, served apart from the rest.
const TRUST = "trust";
// Muxxy's own goals, the sysadmin goals: the name no person may have (owners.SYSTEM).
const SYSTEM = "system";

// What a figure counts, where its name could be read as more.
const ABOUT: Record<string, string> = {
  merged: "Merged pull requests from Muxxy tasks. One closed without merging does not count, and neither does one made outside Muxxy.",
};

const sum = (values: (number | null)[]) => values.reduce<number>((all, v) => all + (v ?? 0), 0);

// How each user takes up Muxxy over time, for the sysadmin (GET /v1/sysadmin/users/activity): a tile for each figure
// over the span, and a chart of the figure picked in each day, week or month from the first record to today. All
// users draws one series, their sum; By user draws one for each user and System, with a chip that hides it, and the
// tiles, the total and the trend count only the users shown. Goals started can be drawn by goal type too. Trend only
// leaves the trend line, the average and the median. It names users and counts, and no goal, task or document. Trust
// score draws a line per Muxxy dev in its place (TrustChart.tsx). By user names every user who did anything, one with
// none of the figure picked too, so nobody goes missing. The table gives every figure at once: a row for each user on
// each day they did something, or for each day of all users.
// devs: how many Muxxy devs there are, for the tile that says how many of them are trusted. Undefined until known.
export function UserActivity({ devs }: { devs?: number }) {
  const { data: found, error, more } = useData(api.userActivity());
  const [picked, setPicked] = useState<string | null>(null);
  const [view, setView] = useState(ALL);
  const [hidden, setHidden] = useState<string[]>([]);
  const [trendOnly, setTrendOnly] = useState(false);
  if (!found && !error) return <Center h={120}><Loader aria-label="Loading each user's activity" /></Center>;
  const figures = found?.figures ?? [];
  const figure = figures.find((f) => f.key === picked) ?? figures[0];
  const trust = found?.trust;
  const scores = picked === TRUST ? trust : undefined;
  const users = found?.users ?? [];
  const n = found?.buckets.length ?? 0;
  // A figure with no goal types draws By user in place of By goal type. Beside the trust scores, whose chips hide a
  // line alone, the tiles count every user.
  const by = scores ? ALL : view === BY_TYPE && !figure?.by_type ? BY_USER : view;
  const shownUsers = by === BY_USER ? users.filter((u) => !hidden.includes(u.user)) : users;
  const types = found?.goal_types ?? [];
  const typeLabel = Object.fromEntries(types.map((t) => [t.key, t.label]));

  // A figure as one series for each user, or for each goal type, leaving out one with nothing to draw.
  const eachUser = (f: ActivityFigure, from: UserFigures[] = users): ChartSeries[] => from.map((u) => ({ key: u.user, values: u.values[f.key] ?? [] }));
  const eachType = (f: ActivityFigure, from: UserFigures[]): ChartSeries[] =>
    types.map((t) => summed(t.key, from.map((u) => ({ key: u.user, values: u.by_type[f.key]?.[t.key] ?? [] })), n));
  // A figure's total over the span for the users shown: users active in it count once each.
  const total = (f: ActivityFigure): number => {
    if (f.unit === "users") return shownUsers.filter((u) => (u.values[f.key] ?? []).some((v) => v > 0)).length;
    if (by === BY_TYPE && f.by_type) return sum(eachType(f, shownUsers).filter((s) => !hidden.includes(s.key)).map((s) => sum(s.values)));
    return sum(shownUsers.map((u) => sum(u.values[f.key] ?? [])));
  };
  // System is no user, so it is never one of the active users.
  const counted = (f: ActivityFigure) => (f.unit === "users" ? users.filter((u) => u.user !== SYSTEM) : users);
  const show = (f: ActivityFigure) => (f.unit === "usd" ? (value: number) => money(value) : countText);

  const per = found?.bucket ?? "day";
  const views = [
    { value: ALL, label: "All users" },
    { value: BY_USER, label: "By user" },
    ...(figure?.by_type ? [{ value: BY_TYPE, label: "By goal type" }] : []),
  ];
  const series = !figure ? [] : by === BY_USER ? eachUser(figure, counted(figure)) : by === BY_TYPE ? eachType(figure, users).filter((s) => sum(s.values) > 0) : [summed(ALL, eachUser(figure), n)];
  // A user or a goal type keeps its color whatever is hidden: its place among every one.
  const order = by === BY_TYPE ? types.map((t) => t.key) : users.map((u) => u.user);
  const label = (key: string) => (key === ALL ? "All users" : key === SYSTEM ? "System" : (typeLabel[key] ?? key));
  // Every figure in one table. By user, whether a user was active says nothing: they have a row only when they were.
  const table = (): Omit<Numbers, "caption"> => {
    const byUser = by === BY_USER;
    const columns = byUser ? figures.filter((f) => f.unit !== "users") : figures;
    const time = (i: number) => timeCell(bucketLabel(found!.buckets[i], per), found!.buckets[i]);
    const cells = (from: UserFigures[], i: number) =>
      columns.map((f) => {
        const value = sum(from.map((u) => u.values[f.key]?.[i] ?? 0));
        return cell(show(f)(value), value);
      });
    const did = (u: UserFigures, i: number) => columns.some((f) => (u.values[f.key]?.[i] ?? 0) > 0);
    return {
      columns: [BUCKET_COLUMN[per], ...(byUser ? ["User"] : []), ...columns.map((f) => f.label)],
      named: byUser ? 1 : 0,
      rows: found!.buckets.flatMap((_, i) =>
        byUser ? shownUsers.filter((u) => did(u, i)).map((u) => [time(i), cell(label(u.user)), ...cells([u], i)]) : [[time(i), ...cells(users, i)]],
      ),
    };
  };
  return (
    <Box data-testid="user-activity">
      {error && <ReadFailed what="each user's activity" error={error} more={more} />}
      {found && users.length === 0 && (
        <Paper withBorder p="lg" radius="md" data-testid="no-activity">
          <Text fw={600}>No activity yet</Text>
          <Text size="sm" c="dimmed">Each user's work and spend show here once they have some.</Text>
        </Paper>
      )}
      {found && figure && users.length > 0 && (
        <>
          <StatGrid data-testid="activity-totals">
            {figures.map((f) => (
              <StatTile key={f.key} label={f.label} value={show(f)(total(f))} info={ABOUT[f.key]} />
            ))}
            {trust && <StatTile label="Trusted devs" value={devs ? `${number(trust.trusted)} of ${number(devs)}` : number(trust.trusted)} />}
          </StatGrid>
          <Paper p="md" withBorder>
            <NativeSelect
              size="xs"
              w={240}
              mb="sm"
              aria-label="Show"
              data={[...figures.map((f) => ({ value: f.key, label: f.label })), ...(trust ? [{ value: TRUST, label: "Trust score" }] : [])]}
              value={scores ? TRUST : figure.key}
              onChange={(e) => setPicked(e.currentTarget.value)}
            />
            {scores ? <TrustChart found={found} trust={scores} order={users.map((u) => u.user)} /> : <SeriesChart
              buckets={found.buckets}
              bucket={found.bucket}
              series={series}
              look="bar"
              label={label}
              color={(key) => seriesColor(key, order)}
              show={show(figure)}
              tick={figure.unit === "usd" ? moneyTick : undefined}
              title={() => `${figure.label} per ${per} from ${date(found.from)} to ${date(found.to)}, ${show(figure)(total(figure))} in all`}
              caption={by === BY_TYPE ? `${figure.label} per ${per}` : `Activity per ${per}`}
              guides={perBucket(per)}
              hide={by === ALL ? undefined : { hidden, onChange: setHidden, every: by === BY_USER ? order : undefined }}
              views={{ label: "Users", value: by, data: views, onChange: setView }}
              trendOnly={{ on: trendOnly, onChange: setTrendOnly }}
              nothing="None"
              numbers={by === BY_TYPE ? { each: "Goal type", figure: figure.label } : table()}
              testId="activity-chart"
              legendTestId="activity-legend"
            />}
          </Paper>
        </>
      )}
    </Box>
  );
}
