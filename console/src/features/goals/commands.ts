import type { Command } from "../../commands";
import { opens } from "../../commands";
import { GOAL } from "./goalCommands";
import { ISSUE } from "./issueCommands";
import { NEED_COMMANDS } from "./needCommands";
import { OPEN_PLAN, PLAN } from "./planCommands";

// What a person does with goals: start a new one, open a goal's plan, every send a goal's, a plan's or an
// issue's button runs (goalCommands.ts, planCommands.ts, issueCommands.ts), and the first button of each need
// (needCommands.ts). The goals' page is a navigation entry, so it has a command already.
export const commands: Command[] = [
  { id: "goals.new", label: "New goal", says: "Opens the form for a new goal.", takes: [], changes: false, keys: "n", runs: opens(() => "/goals/new") },
  OPEN_PLAN,
  ...Object.values(GOAL),
  ...Object.values(PLAN),
  ...Object.values(ISSUE),
  ...NEED_COMMANDS,
];
