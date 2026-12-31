import { sending, sends, taken, type Asks, type Given, type Sends } from "../../commands";

// What a person does with an issue in a goal, each as a command (see goalCommands.ts). Each takes the goal and
// the issue's ref, which the issue's row gives.

const goal = (given: Given) => taken(given, "goal");
const issue = (given: Given) => taken(given, "issue");

const REMOVE_SAYS = "The issue leaves this goal. The goal's label won't add it again, it no longer counts toward the goal being met, and another goal may take it. To bring it back, press Add back under Removed on the Work tab.";
const removeAsks = (says: string): Asks => ({ title: "Remove the issue from the goal", says, confirm: "Remove from goal" });

// Closes an issue in its tracker by where it stands in the goal (planner/close_removed.py): one the goal
// removed, as work that will not be done, and one the plan left for a person, as done.
const close_removed = sending("goals.close_removed", { label: "Close the removed issue as won't do", short: "Close it as won't do" }, "Closes an issue the goal removed, as work that will not be done.", ["goal", "issue"], sends("closeRemovedIssue", (given) => [goal(given), issue(given)]));
const step_done: Sends<"closeRemovedIssue"> & { asks: Asks } = {
  ...close_removed,
  id: "goals.step_done",
  label: "Mark a person's step done",
  short: "Done",
  says: "Closes the issue of a step only a person can take, as done, so the goal goes on.",
  asks: {
    title: "Close the issue as done?",
    says: "Done closes the issue as done in its tracker, even when nothing was built. Press it only when the step is finished.",
    confirm: "Close as done",
  },
};

// Frees an issue left for a person, or one that nothing moves, and plans its goal again (planner/plan_issue_again.py).
const plan_again_issue = sending("goals.plan_again_issue", { label: "Plan the issue again", short: "Plan again" }, "Plans the goal again so a new plan decides on an issue that is stuck or was left for a person.", ["goal", "issue"], sends("planIssueAgain", (given) => [goal(given), issue(given)]));

export const ISSUE = {
  run_anyway: sending("goals.run_anyway", { label: "Run the held issue anyway", short: "Run anyway" }, "Makes the held issue a task, whatever its size and gaps.", ["goal", "issue"], sends("runAnyway", (given) => [goal(given), issue(given)])),
  run_set_aside: sending("goals.run_set_aside", { label: "Run the issue the goal set aside", short: "Run it" }, "Works again on an issue the goal set aside.", ["goal", "issue"], sends("retrySetAside", (given) => [goal(given), issue(given)])),
  undo_split: sending("goals.undo_split", { label: "Undo the issue's split", short: "Undo split" }, "Takes back the parts of a split issue that are not done, so it runs as one task.", ["goal", "issue"], sends("undoSplit", (given) => [goal(given), issue(given)]), {
    title: "Undo the split",
    says: "The parts not done yet close in the tracker and leave the goal. Parts already done stay done, and the issue runs as one task that leaves their work as it is.",
    confirm: "Undo split",
  }),
  // Two commands, since the service refuses to remove an issue whose task has a pull request open until it is
  // told to leave that pull request open.
  remove: sending("goals.remove_issue", { label: "Remove the issue from the goal", short: "Remove from goal" }, "Removes the issue from the goal and cancels its task that has not ended.", ["goal", "issue"], sends("removeIssue", (given) => [goal(given), issue(given), false]), removeAsks(REMOVE_SAYS)),
  remove_leaving_pull_request: sending(
    "goals.remove_issue_leaving_pull_request",
    "Remove the issue from the goal, leaving its pull request open",
    "Removes the issue from the goal, cancels its task and leaves the task's pull request open.",
    ["goal", "issue"],
    sends("removeIssue", (given) => [goal(given), issue(given), true]),
    removeAsks(`${REMOVE_SAYS} Its task is canceled, and the task's pull request stays open for you to merge or close.`),
  ),
  close_removed,
  step_done,
  plan_again_issue,
  add: sending("goals.add_issues", { label: "Add issues to the goal", short: "Add to goal" }, "Adds the issues picked to the goal.", ["goal", "issues"], sends("addIssues", (given) => [goal(given), taken(given, "issues")])),
};
