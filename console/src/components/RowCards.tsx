// Created by the meta-harness in run t-eec67c4b94ea:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import type { ReactNode } from "react";
import { Box, Card, Group, Stack, Text } from "@mantine/core";

export type RowCard = {
  key: string;
  // The card's heading: the row's name.
  name: ReactNode;
  // The other columns, as label and value lines.
  fields: [label: string, value: ReactNode][];
  // Buttons the row has, kept on its card.
  actions?: ReactNode;
  picked?: boolean;
};

// A table's rows as cards on a phone: the table shows from the sm breakpoint up, the cards below it.
// Both are views of the same rows. maxHeight: the cards scroll within it, as the table does within its own.
export function RowCards(props: { table: ReactNode; cards: RowCard[]; before?: ReactNode; maxHeight?: number }) {
  return (
    <>
      <Box visibleFrom="sm" data-testid="rows-table">{props.table}</Box>
      <Stack hiddenFrom="sm" gap="sm" data-testid="rows-cards" mah={props.maxHeight} style={props.maxHeight === undefined ? undefined : { overflowY: "auto" }}>
        {props.before}
        {props.cards.map((c) => (
          <Card key={c.key} withBorder padding="sm" style={{ flexShrink: 0 }} data-testid={`card-${c.key}`} data-picked={c.picked || undefined}>
            <Stack gap="xs">
              <div>{c.name}</div>
              {c.fields.map(([label, value]) => (
                <Group key={label} gap="xs" align="flex-start" wrap="nowrap">
                  <Text size="xs" c="dimmed" w={110} style={{ flexShrink: 0 }}>{label}</Text>
                  <Box style={{ minWidth: 0, overflowWrap: "anywhere" }}>{value}</Box>
                </Group>
              ))}
              {c.actions && <Group gap="xs">{c.actions}</Group>}
            </Stack>
          </Card>
        ))}
      </Stack>
    </>
  );
}
