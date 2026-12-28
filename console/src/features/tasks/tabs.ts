// Created by Muxxy in run t-2f80b4e7b193:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

// The task page's tabs, declared once: the page draws the ones that apply (TaskPage.tsx) and the pages list says what
// each shows (speech/pages.ts). Attempts shows once a task has more than one, and Changes, Checks and Reviews once it
// has a pull request.
export interface TaskTab {
  id: "timeline" | "terminal" | "attempts" | "changes" | "checks" | "reviews" | "spend";
  label: string;
  says: string;
  phrases: string[];
}

export const TASK_TABS: TaskTab[] = [
  { id: "timeline", label: "Timeline", says: "What happened in the task, step by step.", phrases: ["show the timeline of {task}", "what happened in {task}", "open the history of {task}", "list the steps of {task}"] },
  { id: "terminal", label: "Terminal", says: "The agent's live output while it works on the task.", phrases: ["show the terminal of {task}", "open the agent output for {task}", "what is the agent typing in {task}", "watch {task} run"] },
  { id: "attempts", label: "Attempts", says: "The attempts made at the task side by side.", phrases: ["show the attempts of {task}", "open the attempts tab of {task}", "compare the attempts for {task}", "how many tries did {task} take"] },
  { id: "changes", label: "Changes", says: "The code the task changed in its pull request.", phrases: ["show the changes of {task}", "what code did {task} change", "open the diff of {task}", "show the pull request changes for {task}"] },
  { id: "checks", label: "Checks", says: "The code host's checks on the task's pull request.", phrases: ["show the checks of {task}", "did the checks pass for {task}", "open the checks tab of {task}", "which checks failed on {task}"] },
  { id: "reviews", label: "Reviews", says: "The review rounds on the task's pull request.", phrases: ["show the reviews of {task}", "what did the reviewers say about {task}", "open the review rounds of {task}", "list the findings on {task}"] },
  { id: "spend", label: "Spend", says: "What the task has spent on model calls.", phrases: ["show the spend of {task}", "how much did {task} cost", "open the cost of {task}", "what did {task} spend"] },
];
