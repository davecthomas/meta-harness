// Created by Muxxy in run t-8f97769a8e61:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import type { CSSProperties, ComponentProps, ReactNode } from "react";
import { ActionIcon, Group, NativeSelect, Table } from "@mantine/core";
import { IconArrowsSort } from "@tabler/icons-react";
import { RowCards } from "./RowCards";
import { NameCell, DataTable } from "./ui";
import type { Direction, SortState, SortValue } from "./sort";

// One column of a list, said once: it gives the table's heading and cell and the phone card's field.
export type Column<R> = {
  key: string;
  label: string;
  // What the column holds, shown by an "i" beside the heading.
  info?: string;
  cell: (row: R) => ReactNode;
  // Present when the column sorts: what a row holds in it.
  value?: (row: R) => SortValue;
  // The direction the first press takes. Low to high when left out.
  first?: Direction;
  // The column that names the row: it fills the card's top and has the name cell's room.
  name?: boolean;
  // Room for the cell and a test id for it. style: for a column that does not name the row.
  cellProps?: { maw?: number; "data-testid"?: string; style?: CSSProperties };
};

// The sort a list shows: the column and direction, and what a press and the phone's menu do. also: a second sort that
// holds at the same time, for a table whose rows stay in groups (sort.ts useGroupedSort).
export type ColumnSort = SortState & {
  also?: SortState;
  set: (to: SortState) => void;
  press: (key: string, first: Direction) => void;
};

const firstOf = <R,>(c: Column<R>): Direction => c.first ?? 1;

// A list drawn as a table and as phone cards from one list of columns. With sort, a sortable column's heading is a
// button and the phone gets a Sort by menu; without it the headings are plain. The rows come already ordered,
// from sortRows, so a page can cut them to a page's length first.
export function ColumnTable<R>(props: {
  rows: readonly R[];
  columns: readonly Column<R>[];
  rowKey: (row: R) => string;
  sort?: ColumnSort;
  // A leading cell (a box to select the row) and a trailing one (its buttons).
  lead?: (row: R) => ReactNode;
  trail?: (row: R) => ReactNode;
  // What the card keeps in place of lead and trail.
  cardActions?: (row: R) => ReactNode;
  rowProps?: (row: R, index: number) => ComponentProps<typeof Table.Tr>;
  picked?: number;
  // What the table is, for one with no heading of its own over it.
  caption?: string;
  // The least width the table takes before it scrolls sideways, and the height it scrolls within, its headings
  // staying in view.
  minWidth?: number;
  maxHeight?: number;
}) {
  const { columns, sort } = props;
  const sortable = columns.filter((c) => c.value);
  const head = [
    ...(props.lead ? [""] : []),
    ...columns.map((c) => (c.info ? ([c.label, c.info] as const) : c.label)),
    ...(props.trail ? [""] : []),
  ];
  const mark = (key: string) => {
    const by = [sort, sort?.also].find((s) => s?.column === key);
    return !by ? ("none" as const) : by.direction === 1 ? ("ascending" as const) : ("descending" as const);
  };
  const marks = sort ? [...(props.lead ? [undefined] : []), ...columns.map((c) => (c.value ? mark(c.key) : undefined))] : undefined;
  const presses = sort
    ? [
        ...(props.lead ? [undefined] : []),
        ...columns.map((c) => (c.value ? () => sort.press(c.key, firstOf(c)) : undefined)),
      ]
    : undefined;
  const name = columns.find((c) => c.name);

  const menu = sort && sortable.length > 0 && (
    <Group gap="xs" align="flex-end" wrap="nowrap">
      <NativeSelect
        label="Sort by"
        style={{ flex: 1 }}
        value={sort.column}
        data={sortable.map((c) => ({ value: c.key, label: c.label }))}
        onChange={(e) => {
          const c = sortable.find((x) => x.key === e.currentTarget.value);
          if (c) sort.set({ column: c.key, direction: firstOf(c) });
        }}
      />
      <ActionIcon
        variant="default"
        size="lg"
        aria-label={sort.direction === 1 ? "Reverse the order, now low to high" : "Reverse the order, now high to low"}
        onClick={() => sort.set({ column: sort.column, direction: sort.direction === 1 ? -1 : 1 })}
      >
        <IconArrowsSort size={18} />
      </ActionIcon>
    </Group>
  );

  return (
    <RowCards
      before={menu || undefined}
      maxHeight={props.maxHeight}
      table={
        <DataTable head={head} sorted={marks} presses={presses} caption={props.caption} minWidth={props.minWidth} maxHeight={props.maxHeight}>
          {props.rows.map((r, i) => (
            <Table.Tr key={props.rowKey(r)} {...props.rowProps?.(r, i)}>
              {props.lead && <Table.Td w={36}>{props.lead(r)}</Table.Td>}
              {columns.map((c) =>
                c.name ? (
                  <NameCell key={c.key} maw={c.cellProps?.maw} data-testid={c.cellProps?.["data-testid"]}>{c.cell(r)}</NameCell>
                ) : (
                  <Table.Td key={c.key} {...c.cellProps}>{c.cell(r)}</Table.Td>
                ),
              )}
              {props.trail && <Table.Td>{props.trail(r)}</Table.Td>}
            </Table.Tr>
          ))}
        </DataTable>
      }
      cards={props.rows.map((r, i) => {
        const actions = props.cardActions?.(r);
        return {
          key: props.rowKey(r),
          name: name?.cell(r),
          picked: props.picked === i,
          fields: columns.filter((c) => !c.name).map((c): [string, ReactNode] => [c.label, c.cell(r)]),
          actions: actions || undefined,
        };
      })}
    />
  );
}
