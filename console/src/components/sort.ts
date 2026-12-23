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

// The sorted column of a table that is not its page's own list, such as a chart's numbers: kept while the table
// shows and never in the address, whose sort is the list's. A column the table no longer has gives start.
export function useOwnSort(columns: readonly string[], start: SortState) {
  const [picked, set] = useState<SortState>(start);
  const state = columns.includes(picked.column) ? picked : start;
  return { ...state, set, press: (key: string, first: Direction) => set(pressed(state, key, first)) };
}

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
