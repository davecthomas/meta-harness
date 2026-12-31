// Created by the meta-harness in run t-0dc1dc0e11de:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { OverviewTab } from "./OverviewTab";
import { PlanTab } from "./PlanTab";
import { SettingsTab } from "./SettingsTab";
import { SpendTab } from "./SpendTab";
import { WorkTab } from "./WorkTab";
import { GOAL_BUDGET_NEEDS } from "../needActions";
import type { GoalTab } from "./types";

export type { GoalTab, GoalTabProps } from "./types";

// The goal page's tabs, in order. A feature adds a tab with a file of its own and one line here.
// Each names the needs that belong to it by their action (needMarks.tsx): the plan's approval and its questions
// in Plan, a failed, held or stuck task or issue in Work, and the budget in Spend.
export const GOAL_TABS: GoalTab[] = [
  // A document's review is drawn by the review's own part (DocumentReview), which marks each card. The later stops of
  // a goal that stopped after a stage, and Build this plan, are drawn at the top of the page, in no tab (needOwners.ts).
  { id: "overview", label: "Overview", says: "The goal's statement, its repos and where it stands.", phrases: ["show the overview of {goal}", "how is {goal} doing", "open the summary of {goal}", "what is {goal} about"], component: OverviewTab, needs: ["no_repo_found", "review_document", "answer_document", "improve_again"], needAt: "goal-repos" },
  { id: "plan", label: "Plan", says: "The goal's plan, its questions and its approval.", phrases: ["show the plan of {goal}", "open the plan for {goal}", "what is the plan for {goal}", "show {goal}'s plan"], component: PlanTab, needs: ["approve_plan", "fix_plan", "answer_plan", "accept_fix", "settle_wait"], needAt: "goal-plan" },
  {
    id: "work",
    label: "Work",
    says: "The goal's issues and tasks, and what each one is doing.", phrases: ["show the work in {goal}", "open the work tab of {goal}", "what is being built for {goal}", "list the issues of {goal}"],
    component: WorkTab,
    needs: ["merge", "review", "settle_review", "retry", "open_task", "split_or_run", "edit_issue", "read_then_run", "remove_or_run", "plan_or_run", "do_step", "choose_repo", "open_issue", "choose_issues", "choose_pickup", "fix_base", "raise_check_limit", "reopen_pull_request", "approve_change", "change_sent_back", "stuck_goal", "stuck_issue"],
    needAt: "goal-issues",
  },
  { id: "spend", label: "Spend", says: "What the goal has spent and its budget.", phrases: ["show the spend of {goal}", "how much has {goal} cost", "open the budget of {goal}", "what did {goal} spend"], component: SpendTab, needs: GOAL_BUDGET_NEEDS, needAt: "goal-budget" },
  { id: "settings", label: "Settings", says: "The goal's own settings, such as its autonomy and limits.", phrases: ["show the settings of {goal}", "change the settings of {goal}", "open the options for {goal}", "edit {goal}'s limits"], component: SettingsTab },
];

// The tab a goal opens on, from its status alone: its plan while it is planned, its work while it runs, otherwise the overview.
export function openingTab(status: string): string {
  return status === "planning" ? "plan" : status === "active" ? "work" : "overview";
}
