// Created by the meta-harness in run t-eca64466f9af:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { Group, Stack, Text } from "@mantine/core";
import { IconLock } from "@tabler/icons-react";
import type { ReactNode } from "react";

// The one sentence that says a value was fixed when the goal was created.
export const LOCKED_SENTENCE = "Set when the goal was created. It can't be changed.";

// A saved value shown read-only, with a lock and the locked sentence under it.
export function LockedValue({ children, lead }: { children: ReactNode; lead?: string }) {
  return (
    <Stack gap={0} data-testid="locked-value">
      <Text size="sm">{children}</Text>
      <Group gap={4} wrap="nowrap" align="flex-start">
        <IconLock size={14} aria-hidden style={{ marginTop: 3, flex: "none" }} />
        <Text size="sm" c="dimmed">{lead ? `${lead} ${LOCKED_SENTENCE}` : LOCKED_SENTENCE}</Text>
      </Group>
    </Stack>
  );
}
