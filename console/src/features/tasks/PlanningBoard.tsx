import { Group, Paper, SimpleGrid, Stack, Text, Tooltip } from "@mantine/core";
import { api, type MhEvent } from "../../api";
import { Said } from "../../components/Said";
import { SubTitle } from "../../components/ui";
import { useData } from "../../data";
import type { Step } from "./path";
import { Plan } from "./Plan";
import { drafted, saved, summarized } from "./planning";

// Whether a step is the one that saved a planning run's plan: of the planner's own steps, only it links to the plan.
export const savesPlan = (step: Step): boolean => step.kind === "planning" && !!step.url;

// What the step that saved a plan opens to: the plan, and the checklist the run worked by. events: that run's own.
export function SavedPlan({ events }: { events: MhEvent[] }) {
  return (
    <>
      <PlanningBoard events={events} />
      <Plan events={events} />
    </>
  );
}

// A planning task's board: a card for each task its run drafts, as the run records it, with its size once Muxxy
// sizes it and its words after the writing pass once the plan is saved. Under them, the plan's summary and gaps.
// Everything here is what the run and the planner recorded (planning.ts); the page adds nothing.
export function PlanningBoard({ events }: { events: MhEvent[] }) {
  const cards = drafted(events);
  const summary = summarized(events);
  const plan = saved(events);
  // The words the writing pass gave each task, and every task's size, are in the version Muxxy saved from this run:
  // a task it kept from an earlier run keeps its size there without being sized again.
  const version = useData(plan ? api.goalPlanVersion(plan.goalId, plan.version) : null).data;
  const kept = new Map((version?.plan.drafts ?? []).map((d) => [d.draft_id, d] as const));
  if (!cards.length && !summary) return null;
  return (
    <Stack gap="xs" mb="md" data-testid="planning-board">
      <SubTitle>Tasks drafted</SubTitle>
      <SimpleGrid cols={{ base: 1, sm: 2, lg: 3 }} spacing="xs">
        {cards.map((given) => {
          const card = { ...given, size: given.size || kept.get(given.draftId)?.size };
          return (
          <Paper key={card.draftId} withBorder p="xs" radius="md" data-testid="draft-card">
            <Text size="sm" fw={600} lh={1.3} style={{ overflowWrap: "anywhere" }}>{kept.get(card.draftId)?.title || card.title}</Text>
            <Group gap={6} mt={2}>
              <Text size="xs" c="dimmed">{card.repo}</Text>
              {card.size && (
                <Tooltip label={card.reasons.join(" ")} disabled={!card.reasons.length} multiline maw={360} withArrow>
                  <Text size="xs" c={card.size === "large" ? "red" : "dimmed"} data-testid="draft-size">· {card.size}</Text>
                </Tooltip>
              )}
            </Group>
            {card.waitsOn.length > 0 && <Text size="xs" mt={2}>Waits on {card.waitsOn.join(", ")}</Text>}
          </Paper>
          );
        })}
      </SimpleGrid>
      {summary && (
        <Stack gap={4} data-testid="planning-summary">
          {summary.summary && <Text size="sm"><Said raw={summary.summary} inline /></Text>}
          {summary.gaps.length > 0 && (
            <>
              <Text size="xs" fw={600}>Gaps</Text>
              {summary.gaps.map((gap) => <Text key={gap} size="xs"><Said raw={gap} inline /></Text>)}
            </>
          )}
          {summary.notes.length > 0 && (
            <>
              <Text size="xs" fw={600}>After it ships</Text>
              {summary.notes.map((note) => <Text key={note} size="xs"><Said raw={note} inline /></Text>)}
            </>
          )}
        </Stack>
      )}
    </Stack>
  );
}
