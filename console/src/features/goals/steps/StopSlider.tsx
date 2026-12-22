// Created by Muxxy in run t-89bf4de48458:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { Slider, Stack, Text } from "@mantine/core";
import { type Stage, stageLabel } from "../../../api";
import { LabelTip } from "../../../components/ui";
import { ReadFailed } from "../../../components/ReadFailed";
import { stopAfterTip, stopTip } from "../../help/tips";
import { LockedValue } from "./locked";

// Stop after: a slider over a goal type's stages. Further right, Muxxy does more. A stage the person may not pick
// shows dimmed and out of reach, and a type with one stop shows the slider fixed at it.
export function StopSlider(props: {
  // The track, in order.
  stages: readonly Stage[];
  // The stages the person may pick now.
  pickable: readonly Stage[];
  value: Stage;
  // The type's names for its stages (GET /v1/goals/types), else the usual ones.
  labels: Partial<Record<string, string>> | null;
  type: string | null;
  locked?: boolean;
  // Why the list of goal types could not be read, while it never was.
  failed?: { error: string; more?: string } | null;
  onChange: (stop: Stage) => void;
}) {
  const { stages, pickable, value, labels, type, locked, failed } = props;
  const indexes = pickable.map((stage) => stages.indexOf(stage)).filter((i) => i >= 0);
  const choosing = pickable.length >= 2;
  const label = stageLabel(value, labels);
  return (
    <Stack gap={4} data-testid="stop-after" maw={480}>
      <LabelTip label="Stop after" info={stopAfterTip(pickable, type)} />
      {failed && <ReadFailed what="where the goal may stop" error={failed.error} more={failed.more} />}
      <Slider
        min={0}
        max={stages.length - 1}
        step={1}
        label={null}
        mb="md"
        value={stages.indexOf(value)}
        domain={choosing ? [Math.min(...indexes), Math.max(...indexes)] : undefined}
        thumbLabel="Stop after"
        thumbValueText={(i) => stageLabel(stages[i], labels)}
        disabled={Boolean(locked) || !choosing}
        marks={stages.map((stage, i) => {
          const reachable = pickable.includes(stage);
          return {
            value: i,
            label: (
              <Text span size="xs" c={reachable ? undefined : "dimmed"} data-stage={stage} data-pickable={reachable ? "true" : "false"}>
                {stageLabel(stage, labels)}
              </Text>
            ),
          };
        })}
        onChange={(i) => {
          if (pickable.includes(stages[i])) props.onChange(stages[i]);
        }}
      />
      {locked ? (
        <LockedValue lead="Stop after.">{label}</LockedValue>
      ) : choosing ? (
        <Text size="xs" c="dimmed" data-testid="stop-after-says">{stopTip(value, type)}</Text>
      ) : (
        <Text size="xs" c="dimmed" data-testid="stop-after-fixed">This kind of goal always stops after {label}.</Text>
      )}
    </Stack>
  );
}
