// Created by the meta-harness in run t-eca64466f9af:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import type { ReactNode } from "react";
import { ActionIcon, Badge, Group, Paper, Stack, Text } from "@mantine/core";
import { IconCheck, IconLock, IconPencil } from "@tabler/icons-react";
import { LOCKED_SENTENCE } from "./locked";

// One panel of a step flow: its number and question, and once answered and closed, its answer with a pencil.
// A locked panel shows a lock in place of the number and the locked sentence at the right, and has no pencil.
export function StepPanel(props: {
  n: number;
  question: string;
  answer: string;
  open: boolean;
  done: boolean;
  onEdit: () => void;
  locked?: boolean;
  // Whether this step's values differ from the saved ones: says "Changed" beside the question.
  changed?: boolean;
  // A line under the answer while the step is folded.
  hint?: string;
  children?: ReactNode;
}) {
  const closed = props.done && !props.open;
  return (
    <Paper withBorder p={closed ? "sm" : "lg"} radius="md" maw={960} data-testid={`step-${props.n}`} data-open={props.open || undefined} data-locked={props.locked || undefined}>
      <Group justify="space-between" wrap="nowrap" align="center">
        <Group gap="sm" wrap="nowrap">
          {props.locked ? (
            <Badge size="lg" circle variant="light" color="gray" data-testid={`lock-${props.n}`} role="img" aria-label="Locked">
              <IconLock size={14} />
            </Badge>
          ) : (
            <Badge size="lg" circle variant={closed ? "light" : "filled"} color={closed ? "teal" : undefined}>
              {closed ? <IconCheck size={14} /> : props.n}
            </Badge>
          )}
          <Stack gap={0}>
            <Group gap="xs" wrap="wrap">
              <Text fw={600}>{props.question}</Text>
              {props.changed && <Badge size="sm" variant="light" color="orange" data-testid={`changed-${props.n}`}>Changed</Badge>}
            </Group>
            {!props.open && props.done && <Text size="sm" c="dimmed" data-testid={`answer-${props.n}`}>{props.answer}</Text>}
            {!props.open && props.done && props.hint && <Text size="sm" c="dimmed" data-testid={`hint-${props.n}`}>{props.hint}</Text>}
          </Stack>
        </Group>
        {props.locked ? (
          <Text size="sm" c="dimmed" ta="right" data-testid={`locked-${props.n}`}>{LOCKED_SENTENCE}</Text>
        ) : (
          !props.open && props.done && (
            <ActionIcon variant="subtle" aria-label={`Change: ${props.question}`} onClick={props.onEdit}>
              <IconPencil size={18} />
            </ActionIcon>
          )
        )}
      </Group>
      {/* Shown at once, not animated: a panel that opens is where the eye already is. */}
      {props.open && <Stack gap="md" mt="md">{props.children}</Stack>}
    </Paper>
  );
}
