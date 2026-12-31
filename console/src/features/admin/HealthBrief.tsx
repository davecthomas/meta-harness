import { Table, Text } from "@mantine/core";
import { api } from "../../api";
import { Refreshing } from "../../components/Refreshing";
import { StateLabel, type State } from "../../components/StateLabel";
import { DataTable, Empty, ErrorAlert, PageHeader, usePageTitle } from "../../components/ui";
import { useAccess } from "../../access";
import { useData } from "../../data";
import { dateTimeWithZone, number, timeOrDay } from "../../display";
import type { HealthLine } from "./api";
import { STATES } from "./HealthCard";
import { HealthPage } from "./HealthPage";

// Muxxy Health for someone who does not read its problems (health/brief.py): what is wrong with Muxxy itself and how
// far each fix is, counted, with nothing that was logged. An outside system that is down is on the notice over every
// page (components/Outside.tsx), so it is not repeated here.

// What a line counts, by its kind.
function what({ kind, count }: HealthLine): string {
  if (kind === "setup") return `${number(count)} ${count === 1 ? "setting" : "settings"} wrong or missing`;
  return `${number(count)} ${count === 1 ? "defect" : "defects"}`;
}

// How far the fix is. A setting waits for an admin, whatever its state. A defect says its state as its card does, but
// for one nobody has filed: a reader wants to know that no fix has started.
function fix({ kind, state }: HealthLine): [State, string] {
  if (state === "unknown") return ["warn", "Unknown"];
  if (kind === "setup") return ["warn", "Waits for an admin"];
  if (state === "seen") return ["warn", "No fix started"];
  return STATES[state] ?? ["info", state];
}

function HealthBrief() {
  usePageTitle("Muxxy Health");
  const { data: brief, error, more, refreshing } = useData(api.healthBrief());
  return (
    <>
      <PageHeader title="Muxxy Health" actions={<Refreshing on={refreshing} />} />
      <ErrorAlert error={error} more={more} next={brief && "The list may be out of date."} />
      <Text size="sm" mb="md">Problems in Muxxy itself in the last week. A problem with your own task shows on that task.</Text>
      {brief?.incomplete && <Text role="status" size="sm" mb="md">Some health reports are missing. Muxxy may have more problems than this list shows.</Text>}
      {brief && !error && !brief.incomplete && brief.lines.length === 0 && <Empty>Nothing in Muxxy needs a fix now.</Empty>}
      {brief && brief.lines.length > 0 && (
        <DataTable head={["Problem", "Where", "Fix", "Last seen"]} minWidth={560}>
          {brief.lines.map((line) => {
            const [state, words] = fix(line);
            return (
              <Table.Tr key={`${line.kind}:${line.service}:${line.state}`} data-testid="health-brief-line">
                <Table.Td><Text size="sm">{what(line)}</Text></Table.Td>
                <Table.Td><Text size="sm">{line.service || "Muxxy's setup"}</Text></Table.Td>
                <Table.Td><StateLabel state={state}>{words}</StateLabel></Table.Td>
                <Table.Td>{line.last_seen && <Text size="sm" c="dimmed" title={dateTimeWithZone(line.last_seen)}>{timeOrDay(line.last_seen)}</Text>}</Table.Td>
              </Table.Tr>
            );
          })}
        </DataTable>
      )}
    </>
  );
}

// The Muxxy Health page: every problem for whoever reads them, and the brief for anyone else.
export function MuxxyHealth() {
  return useAccess().reads("health") ? <HealthPage /> : <HealthBrief />;
}
