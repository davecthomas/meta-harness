// Created by the meta-harness in run t-0dc1dc0e11de:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { OverviewTab } from "./OverviewTab";
import { PlanTab } from "./PlanTab";
import { SettingsTab } from "./SettingsTab";
import { SpendTab } from "./SpendTab";
import { WorkTab } from "./WorkTab";
import type { GoalTab } from "./types";

export type { GoalTab, GoalTabProps } from "./types";

// The goal page's tabs, in order. A feature adds a tab with a file of its own and one line here.
export const GOAL_TABS: GoalTab[] = [
  { id: "overview", label: "Overview", component: OverviewTab },
  { id: "plan", label: "Plan", component: PlanTab },
  { id: "work", label: "Work", component: WorkTab },
  { id: "spend", label: "Spend", component: SpendTab },
  { id: "settings", label: "Settings", component: SettingsTab },
];

// The tab a goal opens on: its plan while it is planned, its work while it runs, otherwise the overview.
export function openingTab(status: string): string {
  return status === "planning" ? "plan" : status === "active" ? "work" : "overview";
}
