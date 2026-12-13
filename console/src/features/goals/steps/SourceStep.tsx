// Created by the meta-harness in run t-bec293ff84ae:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { SimpleGrid, Paper, Stack, Text, UnstyledButton } from "@mantine/core";
import { StepPanel } from "./StepPanel";
import { SOURCES, type Source } from "./sources";
import type { GoalForm } from "./useGoalForm";

// Step 1, "What does the goal start from?": the four starts. Its one field, "source", can be locked, and then
// the step folds to its answer as a locked panel.
export function SourceStep(props: {
  form: GoalForm;
  locked: ReadonlySet<string>;
  open: boolean;
  onEdit: () => void;
  onChoose: (next: Source) => void;
  // Whether the trackers have been read, and whether any real one is set up: Issues needs one.
  trackersRead: boolean;
  hasTracker: boolean;
}) {
  const { form } = props;
  const locked = props.locked.has("source");
  return (
    <StepPanel n={1} question="What does the goal start from?" answer={form.sourceAnswer} open={props.open && !locked} done={!!form.source} locked={locked} onEdit={props.onEdit}>
      <SimpleGrid cols={{ base: 1, sm: 2, md: 4 }} spacing="md">
        {SOURCES.map((s) => {
          const blocked = s.value === "issues" && props.trackersRead && !props.hasTracker;
          return (
            <UnstyledButton key={s.value} disabled={blocked} onClick={() => props.onChoose(s.value)} data-testid={`source-${s.value}`} aria-pressed={form.source === s.value}>
              <Paper withBorder p="md" radius="md" h="100%" className="mh-choice" data-chosen={form.source === s.value || undefined} style={{ opacity: blocked ? 0.5 : 1 }}>
                <Stack gap={6}>
                  <s.icon size={22} />
                  <Text fw={600}>{s.label}</Text>
                  <Text size="sm" c="dimmed">{blocked ? "No issue tracker is set up yet. An admin adds one under Configuration, Trackers." : s.says}</Text>
                </Stack>
              </Paper>
            </UnstyledButton>
          );
        })}
      </SimpleGrid>
    </StepPanel>
  );
}
