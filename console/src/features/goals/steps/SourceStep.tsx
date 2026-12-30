// Created by the meta-harness in run t-bec293ff84ae:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { Anchor, Badge, Group, Loader, SimpleGrid, Paper, Stack, Text, UnstyledButton } from "@mantine/core";
import { Link } from "react-router-dom";
import { StepPanel } from "./StepPanel";
import { blocked as blockedCard, cardsFor, cardsOf, questionOf, type Source } from "./sources";
import type { GoalForm } from "./useGoalForm";
import { api } from "../../../api";
import { useData } from "../../../data";
import { ReadFailed } from "../../../components/ReadFailed";

// Step 1, "What does the goal start from?": the starts a person may pick, the Self-healing system card for a
// sysadmin among them. Each card is a goal type the planner serves, with its label and words (cardsOf). Until the
// first read of the list ends, the step says it is reading it. When the read fails, the step says why and still offers
// the cards by their labels. Its one field, "source", can be locked, and then the step folds to its answer as a locked
// panel.
export function SourceStep(props: {
  form: GoalForm;
  locked: ReadonlySet<string>;
  open: boolean;
  onEdit: () => void;
  onChoose: (next: Source) => void;
  // Whether the trackers have been read, and whether any real one is set up: Issues needs one.
  trackersRead: boolean;
  hasTracker: boolean;
  // Whether the person changes the goals Muxxy runs on itself (a sysadmin), who alone sees the Self-healing system card.
  startsSystemGoals?: boolean;
  // The open goal that already watches System health's label: its card links to it and starts no other.
  running?: { id: string; title: string } | null;
}) {
  const { form } = props;
  const locked = props.locked.has("source");
  const types = useData(api.goalTypes());
  const all = cardsOf(types.data?.types);
  const cards = cardsFor(all, Boolean(props.startsSystemGoals));
  const reading = !types.data && !types.error;
  // The answer names the start the goal has, which Change goal shows whoever opens it.
  const answer = all.find((s) => s.value === form.source)?.label ?? "";
  return (
    <StepPanel n={1} question={questionOf(1, form.source)} answer={answer} open={props.open && !locked} done={!!form.source} locked={locked} onEdit={props.onEdit}>
      {types.error && <ReadFailed what="the kinds of goal" error={types.error} more={types.more} />}
      {reading ? (
        <Group gap="sm" aria-busy="true" data-testid="sources-reading">
          <Loader size="sm" />
          <Text size="sm">Reading the kinds of goal.</Text>
        </Group>
      ) : (
        <SimpleGrid cols={{ base: 1, sm: 2, md: cards.length }} spacing="md">
          {cards.map((s) => {
            const blocked = blockedCard(s.value, props.trackersRead, props.hasTracker);
            const running = s.value === "self_healing" ? props.running : null;
            const face = (
              <Paper withBorder p="md" radius="md" h="100%" className="mh-choice" data-chosen={(form.source === s.value && !running) || undefined} style={{ opacity: blocked ? 0.5 : 1 }}>
                <Stack gap={6}>
                  <s.icon size={22} />
                  <Group gap={6} wrap="wrap">
                    <Text fw={600}>{s.label}</Text>
                    {s.sysadmin && <Badge size="sm" variant="light">Sysadmin</Badge>}
                  </Group>
                  {running ? (
                    <Text size="sm" c="dimmed" data-testid="self-healing-running">
                      An open goal already does this: <Anchor component={Link} to={`/goals/${running.id}`} size="sm">{running.title}</Anchor>.
                    </Text>
                  ) : blocked || s.says ? (
                    <Text size="sm" c="dimmed">{blocked ? "No issue tracker is set up yet. An admin adds one under Configuration, Trackers." : s.says}</Text>
                  ) : null}
                </Stack>
              </Paper>
            );
            // A card whose goal already runs is no button: its link opens that goal.
            return running ? (
              <div key={s.value} data-testid={`source-${s.value}`}>{face}</div>
            ) : (
              <UnstyledButton key={s.value} disabled={blocked} onClick={() => props.onChoose(s.value)} data-testid={`source-${s.value}`} aria-pressed={form.source === s.value}>
                {face}
              </UnstyledButton>
            );
          })}
        </SimpleGrid>
      )}
    </StepPanel>
  );
}
