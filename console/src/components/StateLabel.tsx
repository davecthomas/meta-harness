import type { ReactNode } from "react";
import { Group, Text } from "@mantine/core";
import { IconAlertTriangle, IconCircleCheck, IconExclamationCircle, IconInfoCircle, IconLock } from "@tabler/icons-react";

// How something stands, as a label: an icon that says whether it is fine, and plain words. It has no fill and
// no edge, so it never reads as a button. A filled pill beside real buttons was pressed for one ("Set up").
// The words are one color everywhere; the icon carries the state.
export type State = "good" | "warn" | "attention" | "info" | "readonly";

const ICONS = {
  good: { icon: IconCircleCheck, color: "var(--mantine-color-teal-7)", says: "Fine" },
  warn: { icon: IconAlertTriangle, color: "var(--mantine-color-orange-7)", says: "Warning" },
  attention: { icon: IconExclamationCircle, color: "var(--mantine-color-red-7)", says: "Needs attention" },
  info: { icon: IconInfoCircle, color: "var(--mantine-color-dimmed)", says: "Note" },
  readonly: { icon: IconLock, color: "var(--mantine-color-dimmed)", says: "Read only" },
};

export function StateLabel({ state, children, testId }: { state: State; children: ReactNode; testId?: string }) {
  const { icon: Icon, color, says } = ICONS[state];
  return (
    <Group gap={4} wrap="nowrap" component="span" display="inline-flex" data-state={state} data-testid={testId} style={{ cursor: "default" }}>
      <Icon size={16} color={color} aria-label={says} role="img" />
      <Text span size="sm" fw={500}>{children}</Text>
    </Group>
  );
}
