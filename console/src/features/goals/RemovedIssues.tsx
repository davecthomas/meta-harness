import { useState } from "react";
import { Group, Paper, Stack, Text, UnstyledButton } from "@mantine/core";
import { IconChevronDown, IconChevronRight } from "@tabler/icons-react";
import { api, refLabel } from "../../api";
import { IssueLink } from "../../components/ui";
import { ReadFailed } from "../../components/ReadFailed";
import { ActionButton } from "../../components/ActionButton";
import { described } from "../../commands";
import { useData } from "../../data";
import type { RemovedIssue } from "./api";
import { ISSUE } from "./issueCommands";

// On the goal's page, below what it set aside: the issues taken out of the goal, each with Add back. Taking an issue
// out is the one way its label stops bringing it in (planner/membership.py), so this list is the one way back in,
// whatever the goal is made from. Folded under its count, and open with a click.
export function RemovedIssues({ goalId, readOnly, onChanged }: { goalId: string; readOnly: boolean; onChanged: () => void }) {
  const read = useData(api.removedIssues(goalId));
  const [open, setOpen] = useState(false);
  const removed: RemovedIssue[] = read.data ?? [];
  if (!removed.length) return read.error ? <ReadFailed what="the issues taken out of this goal" error={read.error} more={read.more} /> : null;
  return (
    <Paper withBorder p="md" radius="md" mt="md" data-testid="removed-issues">
      <UnstyledButton onClick={() => setOpen((now) => !now)} aria-expanded={open}>
        <Group gap={6} wrap="nowrap">
          {open ? <IconChevronDown size={16} aria-hidden /> : <IconChevronRight size={16} aria-hidden />}
          <Text fw={600}>Removed ({removed.length})</Text>
        </Group>
      </UnstyledButton>
      {open && (
        <Stack gap="sm" mt="xs">
          <Text size="sm" c="dimmed">The goal's label doesn't bring these back. Add one back to take it in again.</Text>
          {removed.map((issue) => {
            const name = issue.title || refLabel(issue.ref);
            return (
              <Group key={issue.ref} justify="space-between" wrap="nowrap" align="flex-start">
                <Text size="sm" fw={500} style={{ minWidth: 0 }}>
                  {name} <IssueLink issueRef={issue.ref} mono />
                </Text>
                {!readOnly && (
                  <ActionButton
                    size="xs"
                    variant="default"
                    aria-label={`Add back: ${name}`}
                    style={{ flexShrink: 0 }}
                    doing="Adding…"
                    run={async (run) => {
                      await run(described(ISSUE.add, { goal: goalId, issues: [issue.ref] }));
                      onChanged();
                    }}
                  >
                    Add back
                  </ActionButton>
                )}
              </Group>
            );
          })}
        </Stack>
      )}
    </Paper>
  );
}
