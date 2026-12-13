import type { Command } from "../../commands";
import { opens } from "../../commands";
import { NEED_COMMANDS } from "./needCommands";

// What a person does with goals from anywhere: start a new one, and the first button of each need
// (needCommands.ts). The goals' page is a navigation entry, so it has a command already.
export const commands: Command[] = [
  { id: "goals.new", label: "New goal", says: "Opens the form for a new goal.", takes: [], changes: false, keys: "n", runs: opens(() => "/goals/new") },
  ...NEED_COMMANDS,
];
