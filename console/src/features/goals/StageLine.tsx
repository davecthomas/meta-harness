import { Fragment } from "react";
import { Group, Text } from "@mantine/core";
import { IconFlag } from "@tabler/icons-react";
import { stageLabel, type Goal } from "../../api";

// A goal's stages in order, as the planner serves them: the stage the goal is in stands out, and a flag marks the
// one it stops after. Nothing for a goal with one stage, or from a planner that serves none.
export function StageLine({ goal }: { goal: Pick<Goal, "stages" | "stage" | "stop" | "ended" | "stage_labels"> }) {
  const stages = goal.stages ?? [];
  if (stages.length < 2) return null;
  const at = goal.stage ? stages.indexOf(goal.stage) : -1;
  return (
    <Group gap={6} wrap="wrap" data-testid="stage-line" aria-label="Stages">
      {stages.map((stage, i) => (
        <Fragment key={stage}>
          {i > 0 && <Text size="sm" c="dimmed" aria-hidden>·</Text>}
          <Group gap={2} wrap="nowrap" data-stage={stage} data-current={i === at && !goal.ended ? "true" : undefined} data-stop={stage === goal.stop ? "true" : undefined}>
            <Text size="sm" fw={i === at && !goal.ended ? 700 : 400} c={i === at && !goal.ended ? undefined : "dimmed"}>{stageLabel(stage, goal.stage_labels)}</Text>
            {stage === goal.stop && i < stages.length - 1 && (
              <span role="img" aria-label={`Stops after ${stageLabel(stage, goal.stage_labels)}`} title={`Stops after ${stageLabel(stage, goal.stage_labels)}`} style={{ display: "inline-flex" }}>
                <IconFlag size={12} />
              </span>
            )}
          </Group>
        </Fragment>
      ))}
    </Group>
  );
}
