// Created by Muxxy in run t-8f97769a8e61:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { expect, test } from "vitest";
import { renderHook, act } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import type { ReactNode } from "react";
import { sortRows, sortRowsBy, useGroupedSort, useSort } from "./sort";

const rows = [
  { id: "a", n: 2 as number | null },
  { id: "b", n: null },
  { id: "c", n: 1 },
  { id: "d", n: 2 },
  { id: "e", n: null },
];
const ids = (r: typeof rows) => r.map((x) => x.id).join("");

test("a blank is last in both directions and ties keep the order given", () => {
  expect(ids(sortRows(rows, (r) => r.n, 1))).toBe("cadbe");
  expect(ids(sortRows(rows, (r) => r.n, -1))).toBe("adcbe");
});

function hook(url: string) {
  const wrapper = ({ children }: { children: ReactNode }) => <MemoryRouter initialEntries={[url]}>{children}</MemoryRouter>;
  return renderHook(() => ({ sort: useSort(["name", "ran"], { column: "name", direction: 1 }), at: useLocation() }), { wrapper });
}

test("the sort is held in the address and the rest of the address stays", () => {
  const { result } = hook("/tasks?show=met");
  expect(result.current.sort.column).toBe("name");
  act(() => result.current.sort.press("ran", -1));
  expect(result.current.at.search).toContain("show=met");
  expect(result.current.sort).toMatchObject({ column: "ran", direction: -1 });
  act(() => result.current.sort.press("ran", -1));
  expect(result.current.sort.direction).toBe(1);
});

test("a reload of the same address gives the same sort", () => {
  const { result } = hook("/tasks?show=met&sort=ran&dir=desc");
  expect(result.current.sort).toMatchObject({ column: "ran", direction: -1 });
  expect(hook("/tasks?sort=nope&dir=desc").result.current.sort).toMatchObject({ column: "name", direction: 1 });
});

test("a table's own sort goes back to its start when the column it sorted by is gone", () => {
  const { result, rerender } = renderHook(({ columns }) => useGroupedSort(columns, columns, { column: "day", direction: -1 }), { initialProps: { columns: ["day", "user"] } });
  act(() => result.current.press("user", 1));
  expect(result.current).toMatchObject({ column: "user", direction: 1 });
  rerender({ columns: ["day"] });
  expect(result.current).toMatchObject({ column: "day", direction: -1 });
  act(() => result.current.press("day", -1));
  expect(result.current).toMatchObject({ column: "day", direction: 1 });
});

// Two days that came to the same total, with the rows of each given apart.
const WORK = [
  { id: "a", day: 1, total: 5, n: 1 },
  { id: "b", day: 2, total: 5, n: 2 },
  { id: "c", day: 1, total: 5, n: 4 },
  { id: "d", day: 2, total: 5, n: 3 },
  { id: "e", day: 3, total: 1, n: 1 },
];

test("a grouped sort orders the rows within each group, and a column of the group orders the groups", () => {
  const { result } = renderHook(() => useGroupedSort(["day", "n", "total"], ["day", "total"], { column: "day", direction: -1 }));
  const order = () => sortRowsBy(WORK, (row, column) => row[column as "day" | "n" | "total"], result.current.order).map((row) => row.id).join("");
  expect(order()).toBe("ebdac");
  act(() => result.current.press("n", -1));
  expect(order()).toBe("edbca");
  expect(result.current).toMatchObject({ column: "n", direction: -1, also: { column: "day", direction: -1 } });
  // The days turn around and the rows within each stay as they were sorted.
  act(() => result.current.press("day", -1));
  expect(order()).toBe("cadbe");
  expect(result.current).toMatchObject({ column: "day", direction: 1, also: { column: "n", direction: -1 } });
  // Days that tie on their total stay apart.
  act(() => result.current.press("total", -1));
  expect(order()).toBe("dbcae");
});
