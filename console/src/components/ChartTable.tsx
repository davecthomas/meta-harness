// Created by the meta-harness in run t-8428d41a637b:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { useState } from "react";
import { Box, Button } from "@mantine/core";
import { ColumnTable, type Column } from "./ColumnTable";
import { sortRows, useOwnSort, type SortValue } from "./sort";

// One cell of a chart's table: the text it shows, and what its column sorts by. value null: it holds nothing, and
// sorts last.
export interface Cell {
  text: string;
  value: SortValue;
}

// A chart's numbers: what the table is, a heading for each column, and the rows. The first column is the time, whose
// value is a number. A list that grows, such as users or repos, is a column that names each one, never a column for
// each. named: the column that names a row, the heading of its card on a phone. The first one when left out.
export interface Numbers {
  caption: string;
  columns: string[];
  rows: Cell[][];
  named?: number;
}

export const cell = (text: string, value: SortValue = text): Cell => ({ text, value });

// A bucket or a day as a cell that sorts by its time.
export const timeCell = (text: string, iso: string): Cell => ({ text, value: Date.parse(iso) });

type Row = { at: number; cells: Cell[] };

// The height the rows scroll within, and about how wide a column reads well: a table of three columns does not
// stretch across a wide page.
const MAX_HEIGHT = 420;
const COLUMN_WIDTH = 260;
const LEAST_COLUMN = 110;

// A chart's numbers as a table, behind a "Show as a table" button under the chart. The chart is a picture;
// the table gives the same figures to a screen reader, a keyboard and anyone who wants the exact value.
export function ChartTable(props: Numbers) {
  const [open, setOpen] = useState(false);
  return (
    <div>
      <Button variant="subtle" size="compact-xs" aria-expanded={open} onClick={() => setOpen((now) => !now)}>
        {open ? "Hide the table" : "Show as a table"}
      </Button>
      {open && <NumbersTable {...props} />}
    </div>
  );
}

// The table itself, for a chart that offers it as a view of its own. Every heading sorts it, and it opens with the
// newest first. A column of numbers sorts high to low first, and one of words from A.
export function NumbersTable({ caption, columns, rows, named = 0 }: Numbers) {
  const sort = useOwnSort(columns, { column: columns[0], direction: -1 });
  const table: Column<Row>[] = columns.map((label, i) => ({
    key: label,
    label,
    name: i === named,
    // A date and a figure stay on one line, as short as they are.
    cellProps: { style: { whiteSpace: "nowrap" } },
    cell: (row) => row.cells[i].text,
    value: (row) => row.cells[i].value,
    first: rows.some((row) => typeof row[i].value === "number") ? -1 : 1,
  }));
  const by = table.find((column) => column.key === sort.column) ?? table[0];
  const sorted = sortRows(rows.map((cells, at): Row => ({ at, cells })), (row) => by.value?.(row) ?? null, sort.direction);
  return (
    <Box mt="xs" maw={columns.length * COLUMN_WIDTH} data-testid="chart-table">
      <ColumnTable rows={sorted} columns={table} rowKey={(row) => String(row.at)} sort={sort} caption={caption} minWidth={columns.length * LEAST_COLUMN} maxHeight={MAX_HEIGHT} />
    </Box>
  );
}
