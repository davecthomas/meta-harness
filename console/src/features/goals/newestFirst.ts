// Created by Muxxy in run t-d297c0d1937e:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import type { IssueProgress } from "../../api";

// Newest change first; a row with no date goes last. Shared by the Board and the Table so both order by one time.
export function newestFirst(a: IssueProgress, b: IssueProgress): number {
  const at = (i: IssueProgress) => (i.changed_at ? new Date(i.changed_at).getTime() : -Infinity);
  return at(b) === at(a) ? 0 : at(b) > at(a) ? 1 : -1;
}
