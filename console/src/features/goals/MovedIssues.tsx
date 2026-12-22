// Created by Muxxy in run t-0e3ad64e6bb0:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { Group, Paper, Stack, Text } from "@mantine/core";
import { IssueLink } from "../../components/ui";
import type { MovedIssue } from "./api";
import { HolderLink } from "./HolderLink";

// Who has the issue now, in a row's last words. A goal the reader may not see is named in words, with no link.
function Holder({ holder }: { holder: MovedIssue["holder"] }) {
  if (!holder) return <Text size="sm" c="dimmed">No goal has it now</Text>;
  const id = holder.another ? "" : holder.system_health ? "system" : holder.id;
  return (
    <Text size="sm" c="dimmed" component="span">
      Now in <HolderLink id={id} title={holder.title} />
    </Text>
  );
}

// On the Work tab, above Removed: the issues another goal took from this goal and has now. Always open.
export function MovedIssues({ moved }: { moved: MovedIssue[] }) {
  if (!moved.length) return null;
  return (
    <Paper withBorder p="md" radius="md" mt="md" data-testid="moved-issues">
      <Text fw={600}>In another goal now ({moved.length})</Text>
      <Stack gap="sm" mt="xs">
        {moved.map((issue) => (
          <Group key={issue.ref} justify="space-between" wrap="nowrap" align="flex-start">
            <Text size="sm" fw={500} style={{ minWidth: 0 }}>
              {issue.title} <IssueLink issueRef={issue.ref} mono />
            </Text>
            <div style={{ flexShrink: 0 }}><Holder holder={issue.holder} /></div>
          </Group>
        ))}
      </Stack>
    </Paper>
  );
}
