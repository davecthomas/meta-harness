// Created by the meta-harness in run t-8428d41a637b:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { useState } from "react";
import { Button, Table } from "@mantine/core";

// A chart's numbers as a table, behind a "Show as a table" button under the chart. The chart is a picture;
// the table gives the same figures to a screen reader, a keyboard and anyone who wants the exact value.
export function ChartTable({ caption, columns, rows }: { caption: string; columns: string[]; rows: string[][] }) {
  const [open, setOpen] = useState(false);
  return (
    <div>
      <Button variant="subtle" size="compact-xs" aria-expanded={open} onClick={() => setOpen((now) => !now)}>
        {open ? "Hide the table" : "Show as a table"}
      </Button>
      {open && <NumbersTable caption={caption} columns={columns} rows={rows} />}
    </div>
  );
}

// The table itself, for a chart that offers it as a view of its own.
export function NumbersTable({ caption, columns, rows }: { caption: string; columns: string[]; rows: string[][] }) {
  return (
    <Table.ScrollContainer minWidth={300} mah={320}>
      <Table striped data-testid="chart-table">
        <Table.Caption>{caption}</Table.Caption>
        <Table.Thead>
          <Table.Tr>
            {columns.map((c) => <Table.Th key={c} scope="col">{c}</Table.Th>)}
          </Table.Tr>
        </Table.Thead>
        <Table.Tbody>
          {rows.map((row, i) => (
            <Table.Tr key={i}>
              {row.map((cell, at) => (at === 0 ? <Table.Th key={at} scope="row">{cell}</Table.Th> : <Table.Td key={at}>{cell}</Table.Td>))}
            </Table.Tr>
          ))}
        </Table.Tbody>
      </Table>
    </Table.ScrollContainer>
  );
}
