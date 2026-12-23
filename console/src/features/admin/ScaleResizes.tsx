import { Group, Paper, Stack, Text } from "@mantine/core";
import { AUTO_SCALING, type VmResize } from "../../api";
import { StateLabel } from "../../components/StateLabel";
import { counted, dateTimeWithZone, duration } from "../../display";

// The VM's resizes, newest first: when, from which size to which, who asked, how it went, and how long no sandbox
// could start.

export function ScaleResizes({ resizes }: { resizes: VmResize[] }) {
  return (
    <Paper withBorder p="md" data-testid="scale-resizes">
      <Text fw={650} mb="sm">Resizes</Text>
      <Stack gap="sm" component="ul" style={{ listStyle: "none", margin: 0, padding: 0 }}>
        {resizes.map((resize) => (
          <li key={`${resize.at}:${resize.machine_type}`}>
            <Text fw={600}>{resize.from_machine_type ? `${resize.from_machine_type} to ` : ""}{resize.machine_type}</Text>
            <Group gap="0 var(--mantine-spacing-md)" wrap="wrap">
              <Text size="sm" c="dimmed">{dateTimeWithZone(resize.at)}</Text>
              <Text size="sm" c="dimmed">{askedSaid(resize.asked_by)}</Text>
              {resize.outcome === "failed" ? <StateLabel state="attention">{wentSaid(resize)}</StateLabel> : <Text size="sm" c="dimmed">{wentSaid(resize)}</Text>}
              {resize.stopped_seconds !== null && <Text size="sm" c="dimmed">No task sandbox could start for {duration(resize.stopped_seconds * 1000)}</Text>}
            </Group>
          </li>
        ))}
      </Stack>
    </Paper>
  );
}

// Who asked. The name is left out for a viewer who reads no other user, and null when nobody asked on this page.
function askedSaid(by: string | null | undefined): string {
  if (by === AUTO_SCALING) return "Auto-scaling";
  if (by === undefined) return "Asked for by a sysadmin";
  return by ? `Asked for by ${by}` : "Not asked for on this page";
}

function wentSaid(resize: VmResize): string {
  switch (resize.outcome) {
    case "done":
      return "Done";
    case "failed":
      return resize.tries ? `Failed in ${counted(resize.tries, "deploy")}` : "Failed";
    case "replaced":
      return "Replaced by a later size";
    case "canceled":
      return "Canceled";
    default:
      return resize.when_quiet ? "Waits for a quiet moment" : "Waits for a deploy";
  }
}
