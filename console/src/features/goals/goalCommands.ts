import { sending, sends, taken, type Asks, type Given } from "../../commands";

// What a person does with a goal, each as a command: the send its button runs, under the button's label. The
// goal's pages draw these (components/CommandButton.tsx) or run `described(command, given)` from a dialog of
// their own, so each send is named here and nowhere else (commands.test.ts). A goal's plan has its own list
// (planCommands.ts), and so have its issues (issueCommands.ts).
//
// A command asks first when its button does. Where the button's dialog says more than a fixed sentence can,
// such as how many tasks a cancel stops, the dialog stays in the page and the command asks with the part that
// is always true.

const goal = (given: Given) => taken(given, "goal");

// One send for each move a goal offers (planner/goal_moves.py MOVES). Build this plan, Start and Resume make
// the goal active under the name its state gives the move.
const move = (action: "pause" | "resume" | "reopen" | "sweep") => sends("goalAction", (given) => [goal(given), action]);

const CANCEL_SAYS = "The goal stops picking up new issues. Its tasks that have not started are canceled, and its running tasks are stopped. A task with a pull request open is left as it is.";
const cancelAsks = (says: string): Asks => ({ title: "Cancel the goal", says, confirm: "Cancel goal" });

export const GOAL = {
  build: sending("goals.build", "Build this plan", "Adds the plan's issues to the goal and starts their tasks.", ["goal"], move("resume")),
  start: sending("goals.start", "Start", "Starts the goal, which reads its issues or plans them, then starts their tasks.", ["goal"], move("resume")),
  resume: sending("goals.resume", "Resume", "Makes the goal active again, so its tasks start.", ["goal"], move("resume")),
  pause: sending("goals.pause", "Pause", "Pauses the goal, so no new task starts until it is resumed.", ["goal"], move("pause")),
  reopen: sending("goals.reopen", "Reopen goal", "Reopens the goal, which makes new tasks for its open issues.", ["goal"], move("reopen")),
  sweep: sending("goals.sweep", "Check for new issues now", "Reads the goal's issues from its tracker now, without waiting for its next regular read.", ["goal"], move("sweep")),
  // amount: the new budget. Left out, the planner works the budget out again and records how.
  raise_budget: sending("goals.raise_budget", "Raise budget", "Raises the goal's budget, so its tasks start and carry on.", ["goal"], sends("resumeBudget", (given) => [goal(given), given.amount]), {
    title: "Raise the budget and carry on",
    says: "Raising the budget lets the goal's tasks start and continue. With no amount named, the new budget is what the goal has spent plus the likely cost of its unfinished issues.",
    confirm: "Raise the goal's budget and carry on",
  }),
  change: sending("goals.change", "Change goal", "Saves what should change about the goal and plans the change.", ["goal", "words"], sends("changeGoal", (given) => [goal(given), taken(given, "words")])),
  ask_update: sending("goals.ask_update", "Ask for an update", "Has the planner write an update on the goal now.", ["goal"], sends("askForGoalUpdate", (given) => [goal(given)])),
  watch: sending("goals.watch", "Watch again", "Starts the goal's watch again, so it takes in new issues with its label.", ["goal"], sends("setWatch", (given) => [goal(given), true])),
  stop_watching: sending("goals.stop_watching", "Stop watching", "Stops the goal's watch, so it takes in no new issue and ends once the issues it holds are done.", ["goal"], sends("setWatch", (given) => [goal(given), false])),
  unstick: sending("goals.unstick", "Get tasks moving", "Takes the recommended step for each of the goal's tasks that waits on a person.", ["goal"], sends("unstick", (given) => [goal(given)]), {
    title: "Get the goal's tasks moving?",
    says: "Each task that waits on a person takes the step recommended for it. A task that runs again can spend up to its own spend limit.",
    confirm: "Get tasks moving",
  }),
  fix_base: sending("goals.fix_base", "Fix it", "Starts a task that fixes the default branch.", ["goal"], sends("fixBase", (given) => [goal(given)])),
  rerun_base: sending("goals.rerun_base", "Rerun checks", "Runs the default branch's failed checks again.", ["goal"], sends("rerunBase", (given) => [goal(given)])),
  next_step: sending("goals.next_step", "Start a goal from this", "Starts a new goal from one of the goal's next steps.", ["goal", "step"], sends("startNextStep", (given) => [goal(given), taken(given, "step")])),
  act_as_me: sending("goals.act_as_me", "Act as me", "Makes the goal use your GitHub connection from now on.", ["goal"], sends("goalActAsMe", (given) => [goal(given)])),
  close_left_open: sending("goals.close_left_open", "Close its issues as not planned", "Closes each open issue the ended goal created, as not planned.", ["goal"], sends("closeLeftOpen", (given) => [goal(given)]), {
    title: "Close the goal's open issues?",
    says: "Each is closed in its tracker as work that will not be done, with a note that its goal ended. An issue with a pull request still open is left as it is. You can reopen any of them in the tracker.",
    confirm: "Close them",
  }),
  // Two commands, since a cancel either closes the issues the goal's plan created or leaves them open.
  cancel: sending("goals.cancel", "Cancel goal", "Cancels the goal and ends the work it has not finished.", ["goal"], sends("cancelGoal", (given) => [goal(given), false]), cancelAsks(CANCEL_SAYS)),
  cancel_closing: sending(
    "goals.cancel_closing",
    "Cancel goal and close its issues",
    "Cancels the goal, ends the work it has not finished and closes the open issues its plan created.",
    ["goal"],
    sends("cancelGoal", (given) => [goal(given), true]),
    cancelAsks(`${CANCEL_SAYS} The open issues its plan created are closed in its tracker as not planned. Issues that existed before the goal, and any with a pull request open, are left as they are.`),
  ),
  // The canceled goals a person picked on the goals' page, and the ones the last delete took away.
  delete_canceled: sending("goals.delete_canceled", "Delete canceled goals", "Deletes the canceled goals picked.", ["goals"], sends("deleteCanceledGoals", (given) => [taken(given, "goals")])),
  restore: sending("goals.restore", "Undo the delete", "Brings back the canceled goals a delete took away.", ["goals"], sends("restoreGoals", (given) => [taken(given, "goals")])),
};
