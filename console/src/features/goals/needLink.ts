import { problemCard } from "../admin/healthQuery";
import type { Need, NeedAction } from "./needActions";

// Where a need's row links to (needPage): its task, its goal's page at the need, or, for a need of the deployment, which
// is about no goal, the page that shows what it is about. In a file of its own, so a card's buttons (sizing.tsx) and the
// need's own button (needActions.tsx) both build it.
export const NEED_PARAM = "need";
export const NEED_KEY_PARAM = "key";
// This need belongs to the deployment. Its row, button and command all open Models to replace.
export const REPLACE_MODEL = { label: "Replace the model", to: "/config?kind=ai_models#models-to-replace" };

// A link to a goal's page that opens it at a need, `?need=<action>&key=<key>`: the tab the action belongs to, at
// the card of the need with that key when the tab draws one. Without a key, at the top of the tab's section
// (tabs/needMarks.tsx reads it).
export function needLink(goalId: string, action: string, key?: string | null): string {
  if (!action) return `/goals/${goalId}`;
  const named = key ? `&${NEED_KEY_PARAM}=${encodeURIComponent(key)}` : "";
  return `/goals/${goalId}?${NEED_PARAM}=${encodeURIComponent(action)}${named}`;
}

type Page = (need: Pick<Need, "signature" | "email" | "search">) => string;
const atProblem: Page = (need) => problemCard(need.signature ?? "");
const atLogs: Page = (need) => `/sysadmin/logs?minutes=1440${need.search ? `&q=${encodeURIComponent(need.search)}` : ""}`;
const atTrackers: Page = () => "/config?kind=trackers";
const atServers: Page = () => "/sysadmin/scale";

// The page for each kind of need the planner serves about no goal. Its row, its button and its command read it here.
// tests/planner/test_needs.py fails when the planner serves such a need of a kind this lacks.
const DEPLOYMENT_PAGES: Partial<Record<NeedAction, Page>> = {
  file_health_issue: atProblem,
  send_to_self_healing: atProblem,
  check_health: () => "/sysadmin/health",
  fix_setting: () => "/sysadmin/logs",
  check_events: atLogs,
  fix_problem: atLogs,
  choose_pickup: atTrackers,
  move_filed_issue: atTrackers,
  send_invite: (need) => `/sysadmin/users?invite=${encodeURIComponent(need.email ?? "")}`,
  replace_model: () => REPLACE_MODEL.to,
  servers_due: atServers,
  servers_limit: atServers,
  servers_failed: atServers,
};

// The page for a need of the deployment. The Overview, which lists every need, for a kind this console does not know,
// such as one a newer planner serves while a deploy runs: never the list of goals, which says nothing about it.
export function deploymentPage(need: Need): string {
  return (need.action && DEPLOYMENT_PAGES[need.action]?.(need)) || "/";
}

export function needPage(need: Need & { goal_id?: string }): string {
  if (need.task_id) return `/tasks/${need.task_id}`;
  return need.goal_id ? needLink(need.goal_id, need.action ?? "", need.key) : deploymentPage(need);
}
