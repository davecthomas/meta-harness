// Created by Muxxy in run t-8f97769a8e61:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { expect, test } from "vitest";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { theme } from "../theme";
import { ColumnTable, type Column } from "./ColumnTable";
import { sortRows, useSort } from "./sort";

type Row = { id: string; name: string; n: number | null };
const ROWS: Row[] = [
  { id: "1", name: "pear", n: 2 },
  { id: "2", name: "apple", n: null },
  { id: "3", name: "fig", n: 1 },
];
const COLUMNS: Column<Row>[] = [
  { key: "name", label: "Name", name: true, cell: (r) => r.name, value: (r) => r.name },
  { key: "n", label: "Count", info: "How many", cell: (r) => String(r.n ?? ""), value: (r) => r.n, first: -1 },
];

function List({ sortable }: { sortable: boolean }) {
  const sort = useSort(["name", "n"], { column: "name", direction: 1 });
  const by = COLUMNS.find((c) => c.key === sort.column)!;
  const rows = sortable ? sortRows(ROWS, by.value!, sort.direction) : ROWS;
  return <ColumnTable rows={rows} columns={sortable ? COLUMNS : COLUMNS.map((c) => ({ ...c, value: undefined }))} rowKey={(r) => r.id} sort={sortable ? sort : undefined} />;
}

function show(sortable = true, url = "/") {
  return render(<MantineProvider theme={theme}><MemoryRouter initialEntries={[url]}><List sortable={sortable} /></MemoryRouter></MantineProvider>);
}
const order = () => within(screen.getByTestId("rows-table")).getAllByRole("row").slice(1).map((r) => r.textContent);
const head = (name: RegExp) => screen.getByRole("columnheader", { name });

test("pressing a heading sorts by it, and pressing it again reverses the order", () => {
  show();
  expect(order()).toEqual(["apple", "fig1", "pear2"].map((t) => expect.stringContaining(t.replace(/\d/, ""))));
  expect(head(/Name/).getAttribute("aria-sort")).toBe("ascending");
  fireEvent.click(screen.getByRole("button", { name: "Count" }));
  expect(head(/Count/).getAttribute("aria-sort")).toBe("descending");
  expect(order()[0]).toContain("pear");
  expect(order()[2]).toContain("apple");
  fireEvent.click(screen.getByRole("button", { name: "Count" }));
  expect(head(/Count/).getAttribute("aria-sort")).toBe("ascending");
  expect(order()[0]).toContain("fig");
  expect(order()[2]).toContain("apple");
  expect(head(/Name/).getAttribute("aria-sort")).toBe("none");
});

test("pressing an i does not sort", () => {
  show();
  fireEvent.click(screen.getByRole("button", { name: "What Count is" }));
  expect(head(/Name/).getAttribute("aria-sort")).toBe("ascending");
});

test("the phone's menu sets the same sort", () => {
  show();
  fireEvent.change(screen.getByLabelText("Sort by"), { target: { value: "n" } });
  expect(head(/Count/).getAttribute("aria-sort")).toBe("descending");
  fireEvent.click(screen.getByRole("button", { name: /Reverse the order/ }));
  expect(head(/Count/).getAttribute("aria-sort")).toBe("ascending");
});

test("the sort is there when the same address opens again", () => {
  show(true, "/?x=1&sort=n&dir=asc");
  expect(head(/Count/).getAttribute("aria-sort")).toBe("ascending");
});

test("with no sort passed, there are no heading buttons and no menu", () => {
  show(false);
  expect(screen.queryByRole("button", { name: "Count" })).toBeNull();
  expect(screen.queryByLabelText("Sort by")).toBeNull();
  expect(head(/Count/).getAttribute("aria-sort")).toBeNull();
});
