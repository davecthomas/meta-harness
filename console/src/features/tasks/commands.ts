import type { Command } from "../../commands";
import { TASK, TASK_FORMS } from "./taskCommands";

// What a person does with a task: every send a task's button runs, and the task's forms (taskCommands.ts). The
// tasks' page is a navigation entry, so it has a command already.
export const commands: Command[] = [...Object.values(TASK), ...TASK_FORMS];
