import { IconTarget } from "@tabler/icons-react";
import { IconHeartbeat } from "@tabler/icons-react";
import { GoalHistory, SYSTEM_GOALS, SystemHealthGoals } from "./GoalHistory";
import { ChangeGoalPage } from "./ChangeGoalPage";
import { GoalPage } from "./GoalPage";
import { GoalsPage } from "./GoalsPage";
import { NewGoal } from "./NewGoal";
import { commands } from "./commands";
import type { Feature } from "../types";

export const feature: Feature = {
  routes: [
    { path: "/goals", element: <GoalsPage /> },
    { path: "/goals/new", element: <NewGoal /> },
    { path: "/goals/:goalId/change", element: <ChangeGoalPage /> },
    { path: "/goals/:goalId", element: <GoalPage /> },
    { path: SYSTEM_GOALS, element: <GoalsPage system />, area: "system_goal" },
  ],
  nav: [
    { section: "Operate", label: "Goals", to: "/goals", icon: IconTarget, history: GoalHistory, keys: "g g" },
    // The goals System health started, for whoever reads them (a sysadmin, a Muxxy dev), drawn by the same list and
    // page as every goal.
    { section: "Operate", label: "System Health Goals", to: SYSTEM_GOALS, icon: IconHeartbeat, history: SystemHealthGoals, area: "system_goal" },
  ],
  commands,
};
