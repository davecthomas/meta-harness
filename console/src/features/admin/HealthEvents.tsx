import { useState } from "react";
import { Anchor, Button, Code, Group, Stack, Text, Title } from "@mantine/core";
import { Link } from "react-router-dom";
import { api } from "../../api";
import { ColumnTable, type Column } from "../../components/ColumnTable";
import { ReadFailed, retriesOf } from "../../components/ReadFailed";
import { Said } from "../../components/Said";
import { StateLabel, type State } from "../../components/StateLabel";
import { useData } from "../../data";
import { dateTimeWithZone, number, quickDuration, timeOrDay } from "../../display";
import type { EventCheck, HealthEvents as Events, PassStatus } from "./api";
import { DEFAULTS, writeFilters } from "./healthQuery";

// The Health page's Events part: whether Muxxy's own events arrive, whether any was lost and whether each change had
// one, a line each, and each background pass of the planner once opened. The planner decides how each line stands
// (health/event_checks.py).

// What each line says when its check finds nothing wrong, finds something, and has not run yet.
interface Words {
  good: string;
  bad: string;
  waiting: string;
}

const LOSS: Words = { good: "No event lost in the last day", bad: "Events were lost in the last day", waiting: "" };
const CHANGES: Words = { good: "Every change had its event", bad: "A change had no event", waiting: "Not checked yet: whether every change had its event" };
const arrival = (seconds: number | null): Words => ({
  good: `Events arrive in ${quickDuration((seconds ?? 0) * 1000)}`,
  bad: "An event did not arrive",
  waiting: "Not checked yet: whether events arrive",
});

// What puts a problem's words under its line's label, past the icon (StateLabel: an icon of 16 px and a gap of 4).
const UNDER_LABEL = 20;

// The page at one problem's card, whatever its state.
const cardOf = (signature: string) => `/sysadmin/health?${new URLSearchParams(writeFilters({ ...DEFAULTS, view: "all", q: signature }))}`;

// One check: how it stands, when it looked, and for one that is not good its problem's own words and card.
function Check({ check, words, name }: { check: EventCheck; words: Words; name: string }) {
  // A check that cannot tell says why, and one that has not run yet has nothing to say.
  const state: State = check.good ? "good" : check.good === false ? "attention" : check.says ? "warn" : "info";
  const label = check.good ? words.good : check.good === false ? words.bad : check.says || words.waiting;
  return (
    <Stack gap={2} data-testid={`events-${name}`} data-state={state}>
      <Group gap="sm" wrap="wrap">
        <StateLabel state={state}>{label}</StateLabel>
        {check.at && (
          <Text size="xs" c="dimmed" title={dateTimeWithZone(check.at)}>
            {check.good === false ? "Last seen" : "Checked"} {timeOrDay(check.at)}
          </Text>
        )}
        {check.signature && <Anchor component={Link} to={cardOf(check.signature)} size="sm">See the problem</Anchor>}
      </Group>
      {check.good === false && check.says && <Text size="sm" ml={UNDER_LABEL} style={{ overflowWrap: "anywhere" }}>{check.says}</Text>}
    </Stack>
  );
}

const PASSES: Column<PassStatus>[] = [
  { key: "name", label: "Pass", name: true, cell: (pass) => <Text size="sm" fw={500}>{pass.name}</Text> },
  {
    key: "wakes",
    label: "What wakes it",
    cellProps: { maw: 420 },
    cell: (pass) =>
      pass.on.length ? (
        <Group gap={4}>{pass.on.map((type) => <Code key={type} fz="xs">{type}</Code>)}</Group>
      ) : (
        <Text size="sm">Its timer alone. <Said raw={pass.why} inline /></Text>
      ),
  },
  { key: "by_event", label: "Turns by event", cell: (pass) => <Text size="sm">{number(pass.by_event)}</Text> },
  { key: "by_timer", label: "Turns by timer", cell: (pass) => <Text size="sm">{number(pass.by_timer)}</Text> },
  {
    key: "last_ran",
    label: "Last ran",
    cell: (pass) => (pass.last_ran ? <Text size="sm" title={dateTimeWithZone(pass.last_ran)}>{timeOrDay(pass.last_ran)}</Text> : <Text size="sm">Not yet</Text>),
  },
  { key: "last_error", label: "Last error", cellProps: { maw: 320 }, cell: (pass) => (pass.last_error ? <Said raw={pass.last_error} /> : <Text size="sm">None</Text>) },
];

export function HealthEvents() {
  const { data, error, more } = useData(api.healthEvents());
  const [open, setOpen] = useState(false);
  if (!data && !error) return null;
  return (
    <Stack gap="xs" mb="lg" data-testid="health-events">
      <Title order={2} size="h4">Events</Title>
      {error && <ReadFailed what="how Muxxy's events are doing" error={error} more={more} retries={retriesOf(api.healthEvents())} />}
      {data && <Lines data={data} />}
      {data && data.passes.length > 0 && (
        <Group>
          <Button size="xs" variant="default" aria-expanded={open} onClick={() => setOpen((was) => !was)}>
            {open ? "Hide" : "Show"} {number(data.passes.length)} background {data.passes.length === 1 ? "pass" : "passes"}
          </Button>
        </Group>
      )}
      {data && open && <ColumnTable rows={data.passes} columns={PASSES} rowKey={(pass) => pass.name} />}
    </Stack>
  );
}

function Lines({ data }: { data: Events }) {
  return (
    <Stack gap={6}>
      <Check name="arrival" check={data.arrival} words={arrival(data.arrival.seconds)} />
      <Check name="loss" check={data.loss} words={LOSS} />
      <Check name="changes" check={data.changes} words={CHANGES} />
    </Stack>
  );
}
