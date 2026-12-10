// Created by the meta-harness in run t-c98c3ed7573f:run-2 on harness:pi-lean/openai-responses:gpt-5.6-luna.

import { read, send } from "../../client";
import type { Goal } from "../../api";
import type { GoalPlan, PlanVersion } from "../goals/api";

// The plan page's reads and sends. Keeping their meaning beside their paths lets the store update the page from
// an answer or an event without a page-owned timer, signal, or reload.
export const planApi = {
  goal: (id: string) => read<Goal>(`/v1/goals/${id}`, { on: ["goal", "task", "issue", "plan", "spend"], goal: id, row: "goal" }),
  limits: () => read<{ max_parallel: number | null; max_sandboxes: number | null; track_new_tasks?: boolean }>("/v1/limits", { on: ["config"] }),
  goalPlan: (id: string) => read<GoalPlan>(`/v1/goals/${id}/plan`, { on: ["plan", "goal", "issue"], goal: id }),
  planVersions: (id: string) => read<{ versions: PlanVersion[] }>(`/v1/goals/${id}/plan/versions`, { on: ["plan"], goal: id }),
  undoFix: (id: string) => send<GoalPlan>(`/v1/goals/${id}/plan/undo-fix`, { method: "POST" }, { changes: [{ kinds: ["plan", "goal", "needs"], goal: id }] }),
  setPlanReview: (id: string, on: boolean) => send<Goal>(`/v1/goals/${id}/plan/review-setting`, { method: "PUT", body: JSON.stringify({ on }) }, { changes: [{ kinds: ["goal", "plan"], goal: id }] }),
  reviewPlan: (id: string) => send<GoalPlan>(`/v1/goals/${id}/plan/review`, { method: "POST" }, { changes: [{ kinds: ["plan", "goal", "needs"], goal: id }] }),
  dismissPlanFinding: (id: string, finding: string) => send<GoalPlan>(`/v1/goals/${id}/plan/review/findings/${encodeURIComponent(finding)}/dismiss`, { method: "POST" }, { changes: [{ kinds: ["plan", "goal", "needs"], goal: id }] }),
  replan: (id: string, note: string) => send<GoalPlan>(`/v1/goals/${id}/replan`, { method: "POST", body: JSON.stringify({ note }) }, { changes: [{ kinds: ["plan", "goal", "needs"], goal: id }] }),
  dismissPlanGap: (id: string, version: number, gap: string) => send<GoalPlan>(`/v1/goals/${id}/plan/gaps/dismiss`, { method: "POST", body: JSON.stringify({ version, gap }) }, { changes: [{ kinds: ["plan", "goal", "needs"], goal: id }] }),
  fixFindings: (id: string) => send<GoalPlan>(`/v1/goals/${id}/plan/review/fix`, { method: "POST" }, { changes: [{ kinds: ["plan", "goal", "needs"], goal: id }] }),
  acceptFix: (id: string) => send<unknown>(`/v1/goals/${id}/suggestion/accept`, { method: "POST" }, { changes: [{ kinds: ["plan", "goal", "needs"], goal: id }] }),
  dismissFix: (id: string) => send<unknown>(`/v1/goals/${id}/suggestion/dismiss`, { method: "POST" }, { changes: [{ kinds: ["plan", "goal", "needs"], goal: id }] }),
};
