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
  pages: [
    {
      label: "A goal",
      says: "One goal: its overview, plan, work, spend and settings.",
      phrases: ["open {goal}", "show {goal}", "go to {goal}", "take me to {goal}"],
      address: "/goals/:goal",
      takes: { goal: { kind: "goal" } },
    },
    {
      label: "New goal",
      says: "The form for creating a goal, one step at a time.",
      phrases: ["open New goal", "open the new goal page", "show me the new goal form", "take me to New goal"],
      address: "/goals/new",
      takes: {},
      form: true,
    },
  ],
  nav: [
    { section: "Operate", label: "Goals", says: "Every goal you can see, current and past.", phrases: ["show my goals", "list the goals", "open the goals page", "what goals do I have"], to: "/goals", icon: IconTarget, history: GoalHistory, keys: "g g" },
    // The goals System health started, for whoever reads them (a sysadmin, a Muxxy dev), drawn by the same list and
    // page as every goal.
    { section: "Operate", label: "System Health Goals", says: "The goals that System health started.", phrases: ["show the system health goals", "open health goals", "list goals about system problems", "what goals did system health start"], to: SYSTEM_GOALS, icon: IconHeartbeat, history: SystemHealthGoals, area: "system_goal" },
  ],
  commands,
};
