import { Group, Paper, Stack, Text } from "@mantine/core";
import { AUTO_SCALING, type ServersChange } from "../../api";
import { StateLabel } from "../../components/StateLabel";
import { counted, dateTimeWithZone } from "../../display";
import { taskSandboxes } from "./ScaleAutoscale";
import { listed } from "./serverWords";

// The servers added and removed, newest first: when, which, who asked, how it went, and how many task sandboxes the
// servers run after it. One from before added servers is of the main server's machine type.

export function ScaleChanges({ changes }: { changes: ServersChange[] }) {
  return (
    <Paper withBorder p="md" data-testid="scale-changes">
      <Text fw={650} mb="sm">Servers added and removed</Text>
      <Stack gap="sm" component="ul" style={{ listStyle: "none", margin: 0, padding: 0 }}>
        {changes.map((change) => (
          <li key={change.at}>
            <Text fw={600}>{changeSaid(change)}</Text>
            <Group gap="0 var(--mantine-spacing-md)" wrap="wrap">
              <Text size="sm" c="dimmed">{dateTimeWithZone(change.at)}</Text>
              <Text size="sm" c="dimmed">{askedSaid(change)}</Text>
              {change.outcome === "failed" ? <StateLabel state="attention">{wentSaid(change)}</StateLabel> : <Text size="sm" c="dimmed">{wentSaid(change)}</Text>}
              {change.slots !== null && <Text size="sm" c="dimmed">{taskSandboxes(change.slots)} after</Text>}
            </Group>
          </li>
        ))}
      </Stack>
    </Paper>
  );
}

// "Replaced Server 1 with Server 3" once it is done, and "Replace Server 1 with Server 3" before, or when it was not.
function changeSaid({ added, removed, machine_type: runs, from_machine_type: ran, outcome }: ServersChange): string {
  const past = outcome === "done" ? "d" : "";
  if (added.length && removed.length) return `Replace${past} ${listed(removed)} with ${listed(added)}`;
  if (added.length) return `Add${past && "ed"} ${listed(added)}`;
  if (removed.length) return `Remove${past} ${listed(removed)}`;
  return `${ran ? `${ran} to ` : ""}${runs}`;
}

// Who asked. The name is left out for a viewer who reads no other user, and null when nobody asked on this page. With
// Auto-scaling off, Muxxy still removes a server to fit the limit and replaces one that stays down, and the row does not
// say how the switch stood. So one that leaves no more servers than before names Muxxy, as the Inbox does (informs.py).
function askedSaid({ asked_by: by, added, removed }: ServersChange): string {
  if (by === AUTO_SCALING) return removed.length && added.length <= removed.length ? "Muxxy" : "Auto-scaling";
  if (by === undefined) return "Asked for by a sysadmin";
  return by ? `Asked for by ${by}` : "Not asked for on this page";
}

function wentSaid({ outcome, tries }: ServersChange): string {
  switch (outcome) {
    case "done":
      return "Done";
    case "failed":
      return tries ? `Failed in ${counted(tries, "deploy")}` : "Failed";
    case "replaced":
      return "Replaced by a later change";
    case "canceled":
      return "Canceled";
    default:
      return "Waits for a deploy";
  }
}
