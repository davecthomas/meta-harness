// Created by the meta-harness in run t-8b584eb7b849:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import type { ReactNode } from "react";
import { ActionIcon, Group, Table, Tooltip } from "@mantine/core";
import { IconInfoCircle } from "@tabler/icons-react";

// The "i" the Facts component draws beside a setting's name, for tables that cannot use Facts: hovering or
// focusing it says what the setting decides.
export function InfoTip({ label, info }: { label: string; info: string }) {
  return (
    <Group gap={6} wrap="nowrap" component="span">
      <span>{label}</span>
      <Tooltip label={info} multiline maw={340} withArrow>
        <ActionIcon variant="transparent" color="gray" size="xs" aria-label={`What ${label} is`}>
          <IconInfoCircle size={15} />
        </ActionIcon>
      </Tooltip>
    </Group>
  );
}

// DataTable with an "i" tip on each named column; a column with an empty name has no tip.
export function TipTable(props: { head: [string, string][]; children: ReactNode; minWidth?: number }) {
  return (
    <Table.ScrollContainer minWidth={props.minWidth ?? 720} type="native">
      <Table withTableBorder>
        <Table.Thead>
          <Table.Tr>
            {props.head.map(([label, info]) => (
              <Table.Th key={label || "actions"}>{label ? <InfoTip label={label} info={info} /> : null}</Table.Th>
            ))}
          </Table.Tr>
        </Table.Thead>
        <Table.Tbody>{props.children}</Table.Tbody>
      </Table>
    </Table.ScrollContainer>
  );
}
