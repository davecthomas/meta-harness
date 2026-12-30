// Created by Muxxy in run t-8f97769a8e61:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { useState } from "react";
import { useSearchParams } from "react-router-dom";
import { withParam } from "./withParam";

// 1 is low to high, -1 is high to low.
export type Direction = 1 | -1;
export type SortState = { column: string; direction: Direction };

// What a row holds in a column, to sort by: null when it holds nothing.
export type SortValue = number | string | null;

// The rows ordered by a column's value. A row with nothing in the column goes last in both directions, and rows
// that tie stay in the order given. The rows given are not changed.
export function sortRows<R>(rows: readonly R[], value: (row: R) => SortValue, direction: Direction): R[] {
  return rows
    .map((row, at) => ({ row, at, v: value(row) }))
    .sort((a, b) => {
      if (a.v === null || b.v === null) return a.v === b.v ? a.at - b.at : a.v === null ? 1 : -1;
      const by = a.v < b.v ? -1 : a.v > b.v ? 1 : 0;
      return by * direction || a.at - b.at;
    })
    .map((k) => k.row);
}

// What pressing a heading sorts by: the sorted column reversed, or any other in the direction its first press takes.
const pressed = (now: SortState, key: string, first: Direction): SortState =>
  key === now.column ? { column: key, direction: now.direction === 1 ? -1 : 1 } : { column: key, direction: first };

// The sort of a table whose rows come in groups that stay together, such as the rows of one date. ofGroup: the columns
// that say something of a whole group, such as the date or its total; one of those orders the groups, and any other
// orders the rows within each. So the two sorts hold at once: the one pressed last, and also, the other. order: every
// sort to apply, the first over all the rest; start keeps groups that tie on another column apart. It is kept while the
// table shows and never in the address, whose sort is the page's own list's. A column the table no longer has is left out.
export function useGroupedSort(columns: readonly string[], ofGroup: readonly string[], start: SortState) {
  const [picked, setPicked] = useState<readonly SortState[]>([start]);
  const held = picked.filter((sort) => columns.includes(sort.column));
  const group = held.find((sort) => ofGroup.includes(sort.column)) ?? start;
  const within = held.find((sort) => !ofGroup.includes(sort.column));
  const last = within && held[0] === within ? within : group;
  const set = (to: SortState) => setPicked([to, ...(ofGroup.includes(to.column) ? (within ? [within] : []) : [group])]);
  return {
    ...last,
    also: last === group ? within : group,
    order: [group, start, ...(within ? [within] : [])],
    set,
    press: (key: string, first: Direction) => set(pressed((ofGroup.includes(key) ? group : within) ?? group, key, first)),
  };
}

// The rows in the order of several sorts at once, the first over all the rest.
export const sortRowsBy = <R>(rows: readonly R[], value: (row: R, column: string) => SortValue, order: readonly SortState[]): R[] =>
  order.reduceRight<R[]>((sorted, by) => sortRows(sorted, (row) => value(row, by.column), by.direction), [...rows]);

// The sorted column and its direction, held in the address (?sort=name&dir=desc) so Back and Reload keep them and
// the rest of the address stays. columns: the keys that may sort here; an address that names another gives start.
export function useSort(columns: readonly string[], start: SortState) {
  const [params, setParams] = useSearchParams();
  const asked = params.get("sort");
  const column = asked && columns.includes(asked) ? asked : start.column;
  const direction: Direction = !asked || !columns.includes(asked) ? start.direction : params.get("dir") === "desc" ? -1 : 1;
  const state: SortState = { column, direction };
  const set = (to: SortState) =>
    setParams((was) => withParam(withParam(was, "sort", to.column), "dir", to.direction === 1 ? "asc" : "desc"));
  return { ...state, set, press: (key: string, first: Direction) => set(pressed(state, key, first)) };
}
