import { useCallback } from "react";
import { useMatch, useSearchParams } from "react-router-dom";
import { ISSUE_PARAM } from "../goals/issueAddress";

// What a task page's address asks for: its tab and what the tab opens at.
export type Asks = Record<string, string>;

// The query with the issue the address names now. A planning run can plan several issues, and the address says which
// one's page this is, so every link and tab of the page, each of which writes its whole query, keeps it through here.
function keeping(params: URLSearchParams, asks: Asks): Asks {
  const issue = params.get(ISSUE_PARAM);
  return issue ? { ...asks, [ISSUE_PARAM]: issue } : asks;
}

// Where the page goes for a tab or a run: the same page, at the query given.
export function useTaskQuery(): [URLSearchParams, (asks: Asks) => void] {
  const [params, setParams] = useSearchParams();
  return [params, (asks) => setParams(keeping(params, asks))];
}

// The address of the page of one issue that a planning run planned, from that run's own page. The page is the same from
// the run's address as from its build's.
export function issuePage(run: string, ref: string): string {
  return `/tasks/${run}?${new URLSearchParams({ [ISSUE_PARAM]: ref })}`;
}

// The address of a part of a task's page, such as one run's terminal. On a task's page it is that same page, which
// shows the issue's planning runs and its build alike; anywhere else it is the task's own.
export function useTaskAddress(): (taskId: string, asks: Asks) => string {
  const [params] = useSearchParams();
  const here = useMatch("/tasks/:taskId")?.pathname;
  return useCallback((taskId, asks) => `${here ?? `/tasks/${taskId}`}?${new URLSearchParams(here ? keeping(params, asks) : asks)}`, [here, params]);
}
