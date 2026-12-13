import type { Command } from "../../commands";
import { opens } from "../../commands";
import { GOAL, GOAL_FORMS } from "./goalCommands";
import { ISSUE } from "./issueCommands";
import { NEED_COMMANDS } from "./needCommands";
import { OPEN_PLAN, PLAN } from "./planCommands";

// What a person does with goals: start a new one, open a goal's plan, its settings or its issues, every send a
// goal's, a plan's or an issue's button runs (goalCommands.ts, planCommands.ts, issueCommands.ts), and the first
// button of each need (needCommands.ts). The goals' page is a navigation entry, so it has a command already.
export const commands: Command[] = [
  {
    id: "goals.new",
    label: "New goal",
    says: "Opens the form for a new goal.",
    takes: [],
    changes: false,
    keys: "n",
    // The form's sends, a field's microphone among them, which the New goal form's fields each have.
    names: ["createGoal", "similarGoals", "answerSimilar", "goalTitle", "newGoalNeeds", "draftGoal", "draftFromSpec", "enrichGoal", "speechHeard"],
    runs: opens(() => "/goals/new"),
  },
  OPEN_PLAN,
  ...GOAL_FORMS,
  ...Object.values(GOAL),
  ...Object.values(PLAN),
  ...Object.values(ISSUE),
  ...NEED_COMMANDS,
];
