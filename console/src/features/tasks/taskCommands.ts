import { opens, sending, sends, taken, type Command, type Given } from "../../commands";
import { joined } from "../goals/goalsToWaitFor";

// What a person does with a task, each as a command (see goals/goalCommands.ts). Each takes the task, which the
// task's page gives. The task's pages draw these (components/CommandButton.tsx) or run `described(command,
// given)` from a control of their own, such as the Task Manager's moves, whose dialogs say more than a fixed
// sentence can. A command asks with the part of its question that is always true.

const task = (given: Given) => taken(given, "task");

// What a merge does, said by the task page's Merge and by its question (TaskActions.tsx describe).
export const MERGE_SAYS = "Merges the pull request through the merge queue, even if the goal's auto-merge is off. The task then waits for the checks on the merge commit.";

export const TASK = {
  // commit: the one the page showed, given when the merge approves a change to Muxxy's own repo (shownChange.ts).
  merge: { merges: true, ...sending("tasks.merge", { label: "Merge the task's pull request", short: "Merge" }, "Merges the task's pull request once its checks pass.", { takes: ["task"], may: ["commit"] }, sends("mergeTask", (given) => [task(given), given.commit]), {
    title: "Merge this pull request?",
    says: `${MERGE_SAYS} A merge to the repository's default branch cannot be undone from here.`,
    confirm: "Merge",
  }) },
  // amount: the spend limit for the next runs, from the task's row (Remedies.tsx retryLimit). Left out, the task
  // keeps its own. Two commands, since a retry runs on the task's own models or on a stronger one.
  retry: sending("tasks.retry", { label: "Retry the task", short: "Retry" }, "Sends the task back to the queue to run again.", { takes: ["task"], may: ["amount"] }, sends("retryTask", (given) => [task(given), given.amount])),
  retry_stronger: sending(
    "tasks.retry_stronger",
    { label: "Retry the task with a stronger model", short: "Retry with a stronger model" },
    "Sends the task back to the queue to run again on a stronger model.",
    { takes: ["task"], may: ["amount"] },
    sends("retryTask", (given) => [task(given), given.amount, true]),
  ),
  // amount: as for a retry.
  restart: sending("tasks.restart", { label: "Start the task over", short: "Start over on main" }, "Closes the task's pull request and runs the task again from the latest code.", { takes: ["task"], may: ["amount"] }, sends("restartTask", (given) => [task(given), given.amount]), {
    title: "Start over on main?",
    says: "This closes the pull request and deletes its branch. The task then starts again from the latest code and opens a new pull request.",
    confirm: "Start over on main",
  }),
  restart_checks: sending("tasks.restart_checks", { label: "Restart the task's checks", short: "Restart the checks" }, "Closes the task's pull request and opens it again, so GitHub runs its checks again.", ["task"], sends("restartChecks", (given) => [task(given)]), {
    title: "Restart the checks?",
    says: "Muxxy closes the pull request and opens it again, so GitHub runs its checks again from the start. The pull request merges once they pass.",
    confirm: "Restart the checks",
  }),
  // The pull request Muxxy closed to restart its checks, and GitHub would not reopen: the same send reopens it and
  // sends the task back through its checks (planner/restart_checks_api.py).
  reopen_pull_request: sending("tasks.reopen_pull_request", { label: "Reopen the task's pull request", short: "Reopen the pull request" }, "Reopens the task's pull request, which Muxxy closed to restart its checks, and sends the task back through its checks.", ["task"], sends("restartChecks", (given) => [task(given)])),
  // A message to a running task's agent, by when it reads it, and the choice of one of its attempts: each is a
  // command of its own, though one send carries them all.
  tell: sending("tasks.tell", { label: "Tell the task's agent", short: "Send" }, "Sends the task's agent a message it reads at its next turn.", ["task", "words"], sends("messageTask", (given) => [task(given), taken(given, "words"), "next_turn"])),
  tell_at_stop: sending(
    "tasks.tell_at_stop",
    { label: "Tell the task's agent when it stops", short: "Send when the agent stops" },
    "Sends the task's agent a message it gets when it would otherwise stop.",
    ["task", "words"],
    sends("messageTask", (given) => [task(given), taken(given, "words"), "after_stop"]),
  ),
  stop_after_turn: sending("tasks.stop_after_turn", { label: "Stop the task's run after this turn", short: "Stop after this turn" }, "Ends the task's run after the turn in progress, and keeps its work.", ["task"], sends("messageTask", (given) => [task(given), "", "stop"])),
  pick_attempt: sending("tasks.pick_attempt", { label: "Pick one of the task's attempts", short: "Pick this one" }, "Makes the changes of the attempt picked the task's pull request.", ["task", "attempt"], sends("messageTask", (given) => [task(given), String(taken(given, "attempt")), "choose"])),
  ask: sending("tasks.ask", { label: "Ask Muxxy about the task", short: "Ask" }, "Asks Muxxy a question about the task, which it answers from the task's record.", ["task", "words"], sends("askTask", (given) => [task(given), taken(given, "words")])),
  // The answers to a task held for budget: raise its limit, have it check its goal's budget again, or end it.
  raise_limit: sending("tasks.raise_limit", { label: "Raise the task's spend limit", short: "Raise the limit and carry on" }, "Raises the spend limit of a task held for budget, so the task continues.", ["task", "amount"], sends("decideBudget", (given) => [task(given), "raise", taken(given, "amount")])),
  check_budget: sending("tasks.check_budget", { label: "Check the task's budget again", short: "Check the budget again" }, "Has a task held for its goal's budget check that budget again, and carry on if it allows.", ["task"], sends("decideBudget", (given) => [task(given), "raise"])),
  end: sending("tasks.end", "End the task", "Ends a task held for budget without starting another run.", ["task"], sends("decideBudget", (given) => [task(given), "end"]), {
    title: "End this task?",
    says: "The task ends without starting another run. A pull request it opened stays open. You can start it again with Retry on the task's page.",
    confirm: "End the task",
    cancel: "Keep it waiting",
  }),
  set_attempts: sending("tasks.set_attempts", { label: "Run the task as several attempts", short: "Run attempts" }, "Runs the task as several attempts at once, for you to compare and pick one.", ["task", "count"], sends("setAttempts", (given) => [task(given), taken(given, "count")])),
  proceed_review: sending(
    "tasks.proceed_review",
    { label: "Send the review's findings to be fixed now", short: "Send to fix now" },
    "Ends the review's wait for you, so the fix run starts on the findings left.",
    ["task", "round"],
    sends("proceedReview", (given) => [task(given), taken(given, "round")]),
  ),
  clear: sending("tasks.clear", "Clear the task", "Marks the task done if its pull request merged, and cancels it if not.", ["task"], sends("clearTask", (given) => [task(given)]), {
    title: "Clear the task?",
    says: "Clearing a task marks it done if its pull request merged, and cancels it if not. The pull request stays on GitHub.",
    confirm: "Clear the task",
  }),
  cancel: sending("tasks.cancel", { label: "Cancel the task", short: "Cancel task" }, "Cancels the task, so no more runs start for it.", ["task"], sends("cancelTask", (given) => [task(given)]), {
    title: "Cancel the task?",
    says: "The task ends and no more runs start for it. Its pull request stays open on GitHub.",
    confirm: "Cancel the task",
  }),
};

// The Cancel of a working planning run, on the page of an issue it plans: the same send, in words of its own. others:
// the other issues the run plans, by their short names.
export const STOP_PLANNING = {
  label: "Stop planning",
  title: "Stop planning?",
  cancel: "Keep planning",
  says: (others: string[]): string => [
    "This stops the planning run.",
    others.length > 0 && `It also plans ${joined(others)}, so ${others.length === 1 ? "that stops" : "they stop"} too.`,
    "Muxxy keeps what the run drafted.",
  ].filter(Boolean).join(" "),
};

// The task's forms, each a command that opens the page that holds it and names the sends it runs. A person fills
// the form in: the review of the task's changes, and the approval of its workflow change or of its whole change, each
// read first.
export const APPROVE_CHANGE: Command = {
  id: "tasks.approve_change",
  label: "Approve the task's change",
  says: "Opens the task, where you read its change and approve it or send it back.",
  takes: ["task"],
  changes: false,
  names: ["approveYolo", "reviewAgain", "sendChangeBack"],
  runs: opens((given) => `/tasks/${task(given)}`),
};

export const TASK_FORMS: Command[] = [
  {
    id: "tasks.review",
    label: "Review the task's changes",
    says: "Opens the task's changes, where you review them.",
    takes: ["task"],
    changes: false,
    names: ["claimReview", "releaseReview", "reviewVerdict", "dismissFinding", "commentOnLines"],
    // The task's Changes tab, as reviewLink (reviewing.tsx) opens it.
    runs: opens((given) => `/tasks/${task(given)}?tab=changes`),
  },
  {
    id: "tasks.workflow_change",
    label: "Approve the task's workflow change",
    says: "Opens the task, where you read its workflow change and approve it.",
    takes: ["task"],
    changes: false,
    names: ["approveWorkflowChange"],
    runs: opens((given) => `/tasks/${task(given)}`),
  },
  APPROVE_CHANGE,
];
