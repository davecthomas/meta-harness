import { opens, sending, sends, taken, type Asks, type Command, type Given } from "../../commands";
import type { GoalMove } from "../../api";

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
const move = (action: "pause" | "resume" | "reopen" | "sweep" | "complete") => sends("goalAction", (given) => [goal(given), action]);

// A command that is one of the goal's moves, under the move's name: a caller offers it only for a goal whose
// row lists the move (commands.ts offered), so a paused goal is offered Resume and never Pause. A command that
// changes the goal otherwise goes under `change` (its fields, issues, plan and settings, while it is open) or
// `follow_up` (What's left), so a person whose row lists neither, such as a sysadmin reading another user's goal,
// is offered none of them.
export const asMove = <C extends Command>(move: GoalMove, command: C): C => ({ ...command, move });

const CANCEL_SAYS = "The goal stops picking up new issues. Its tasks that have not started are canceled, and its running tasks are stopped. A task with a pull request open is left as it is.";
const cancelAsks = (says: string): Asks => ({ title: "Cancel the goal", says, confirm: "Cancel goal" });

export const GOAL = {
  build: asMove("build", sending("goals.build", "Build this plan", "Adds the plan's issues to the goal and starts their tasks.", ["goal"], move("resume"))),
  // A goal that stopped after its document's review goes on to a later stop its owner picks (goal_types.later_stops):
  // Improve fixes the document in a pull request as the review asks and stops after that; Plan plans the document
  // and stops once the plan has its approval; Plan and build plans it and builds it once the plan has its approval.
  improve_document: asMove("improve_document", sending("goals.improve_document", { label: "Improve this document", short: "Improve" }, "Fixes the document in a pull request as its review asks, then stops.", ["goal"], sends("nextStage", (given) => [goal(given), "improve"]))),
  plan_document: asMove("plan_document", sending("goals.plan_document", { label: "Plan this document", short: "Plan" }, "Plans the reviewed document, then stops once the plan has its approval.", ["goal"], sends("nextStage", (given) => [goal(given), "plan"]))),
  plan_build_document: asMove("plan_build_document", sending("goals.plan_build_document", { label: "Plan and build this document", short: "Plan and build" }, "Plans the reviewed document, then builds it once the plan has its approval.", ["goal"], sends("nextStage", (given) => [goal(given), "build"]))),
  // A document's review that found something that blocks: review the document again, or go on with the findings open.
  review_document: asMove("change", sending("goals.review_document", "Review again", "Reads the document where it lives and reviews it again.", ["goal"], sends("reviewDocument", (given) => [goal(given)]))),
  accept_document: asMove("change", sending("goals.accept_document", "Accept as it is", "Leaves the review's open findings open and moves the goal on.", ["goal"], sends("acceptDocument", (given) => [goal(given)]))),
  // A question the document's review asks, answered with one of the answers it offers, by its number, or with the
  // owner's own words. Muxxy then writes the answer into the document.
  choose_answer: asMove("change", sending("goals.choose_answer", { label: "Pick an answer to the document's question", short: "Pick this answer" }, "Answers a question the document's review asks with one of the answers it offers.", ["goal", "finding", "option"], sends("answerDocument", (given) => [goal(given), taken(given, "finding"), { option: taken(given, "option") }]))),
  write_answer: asMove("change", sending("goals.write_answer", { label: "Answer the document's question in your own words", short: "Send the answer" }, "Answers a question the document's review asks with what you write.", ["goal", "finding", "words"], sends("answerDocument", (given) => [goal(given), taken(given, "finding"), { words: taken(given, "words") }]))),
  // A plan that finds every part of its goal already done: its owner finishes the goal as met (planner/actions.py FINISH).
  finish: asMove("change", sending("goals.finish", "Finish the goal", "Marks the goal met, since every part of it is already done.", ["goal"], move("complete"))),
  // A review that left a fix, on a goal that stops after its review: fix the document in a pull request, then stop.
  fix_document: asMove("change", sending("goals.fix_document", "Improve the document", "Fixes the document in a pull request as its review asks, then stops.", ["goal"], sends("improveDocument", (given) => [goal(given)]))),
  // A fix of the document that ended without landing: run it again on the same issue.
  improve_again: asMove("change", sending("goals.improve_again", "Improve again", "Runs the document's fix again, on the same issue.", ["goal"], sends("improveDocument", (given) => [goal(given)]))),
  start: asMove("start", sending("goals.start", { label: "Start the goal", short: "Start" }, "Starts the goal, which reads its issues or plans them, then starts their tasks.", ["goal"], move("resume"))),
  resume: asMove("resume", sending("goals.resume", { label: "Resume the goal", short: "Resume" }, "Makes the goal active again, so its tasks start.", ["goal"], move("resume"))),
  pause: asMove("pause", sending("goals.pause", { label: "Pause the goal", short: "Pause" }, "Pauses the goal, so no new task starts until it is resumed.", ["goal"], move("pause"))),
  // A sysadmin's Stop of another user's goal: words is the reason, which its owner reads. The goal's row lists the
  // move only for a sysadmin reading another user's running goal (planner/goal_moves.py stoppable). The area says who
  // reads other users' goals, so no one else is offered it where no row is given, as in a spoken conversation.
  stop: {
    ...asMove("stop", sending("goals.stop", { label: "Stop the goal", short: "Stop" }, "Pauses another user's goal and tells its owner your reason.", ["goal", "words"], sends("stopGoal", (given) => [goal(given), taken(given, "words")]), {
      title: "Stop this goal?",
      says: "The goal pauses as when its owner pauses it, and no new task starts. Its owner gets a notice with your reason and can resume the goal.",
      confirm: "Stop the goal",
    })),
    area: "others_goal",
  },
  // A sysadmin's cancel of the tasks of another person's goal on Muxxy's own repo, where a merge deploys: words is the
  // reason, which its owner reads. The goal's row lists the move (planner/goal_moves.py may_cancel_tasks).
  cancel_tasks: {
    ...asMove("cancel_tasks", sending("goals.cancel_tasks", { label: "Cancel the goal's tasks", short: "Cancel tasks" }, "Cancels every unfinished task of another user's goal on Muxxy's own repo, pauses the goal if it is running, and tells its owner your reason.", ["goal", "words"], sends("cancelGoalTasks", (given) => [goal(given), taken(given, "words")]), {
      title: "Cancel this goal's tasks?",
      says: "Every unfinished task ends, one that is ready to merge included. Its pull request stays open. If the goal is running, it pauses, and its owner can resume it. Its owner gets a notice with your reason.",
      confirm: "Cancel the tasks",
    })),
    area: "others_goal",
  },
  reopen: asMove("reopen", sending("goals.reopen", { label: "Reopen the goal", short: "Reopen goal" }, "Reopens the goal, which makes new tasks for its open issues.", ["goal"], move("reopen"))),
  sweep: asMove("sweep", sending("goals.sweep", "Check for new issues now", "Reads the goal's issues from its tracker now, without waiting for its next regular read.", ["goal"], move("sweep"))),
  // amount: the new budget. Left out, the planner works the budget out again and records how.
  raise_budget: asMove("raise_budget", sending("goals.raise_budget", { label: "Raise the goal's budget", short: "Raise budget" }, "Raises the goal's budget, so its tasks start and carry on.", { takes: ["goal"], may: ["amount"] }, sends("resumeBudget", (given) => [goal(given), given.amount]), {
    title: "Raise the budget and carry on",
    says: "Raising the budget lets the goal's tasks start and continue. With no amount named, the new budget is what the goal has spent plus the likely cost of its unfinished issues.",
    confirm: "Raise the goal's budget and carry on",
  })),
  change: asMove("change", sending("goals.change", { label: "Change the goal", short: "Change goal" }, "Saves what should change about the goal and plans the change.", ["goal", "words"], sends("changeGoal", (given) => [goal(given), taken(given, "words")]))),
  ask_update: asMove("change", sending("goals.ask_update", "Ask for an update", "Has the planner write an update on the goal now.", ["goal"], sends("askForGoalUpdate", (given) => [goal(given)]))),
  watch: asMove("change", sending("goals.watch", { label: "Watch the goal's label again", short: "Watch again" }, "Starts the goal's watch again, so it takes in new issues with its label.", ["goal"], sends("setWatch", (given) => [goal(given), true]))),
  stop_watching: asMove("change", sending("goals.stop_watching", { label: "Stop watching the goal's label", short: "Stop watching" }, "Stops the goal's watch, so it takes in no new issue and ends once the issues it holds are done.", ["goal"], sends("setWatch", (given) => [goal(given), false]))),
  unstick: asMove("change", sending("goals.unstick", { label: "Get the goal's tasks moving", short: "Get tasks moving" }, "Takes the recommended step for each of the goal's tasks that waits on a person.", ["goal"], sends("unstick", (given) => [goal(given)]), {
    title: "Get the goal's tasks moving?",
    says: "Each task that waits on a person takes the step recommended for it. A task that runs again can spend up to its own spend limit.",
    confirm: "Get tasks moving",
  })),
  fix_base: asMove("change", sending("goals.fix_base", { label: "Fix the default branch", short: "Fix it" }, "Starts a task that fixes the default branch.", ["goal"], sends("fixBase", (given) => [goal(given)]))),
  raise_check_limit: asMove("change", sending("goals.raise_check_limit", { label: "Raise the time limit", short: "Raise the limit" }, "Starts a task that raises a check's time limit in the repo's workflow file.", ["goal"], sends("raiseCheckLimit", (given) => [goal(given)]))),
  rerun_base: asMove("change", sending("goals.rerun_base", { label: "Rerun the default branch's checks", short: "Rerun checks" }, "Runs the default branch's failed checks again.", ["goal"], sends("rerunBase", (given) => [goal(given)]))),
  // items: the keys of the follow-ups, left issues and suggestions it starts from. stops_after: plan for "Plan it
  // first", build for "Plan and build".
  start_from_whats_left: asMove("follow_up", sending(
    "goals.start_from_whats_left",
    { label: "Start a goal from What's left", short: "Start a goal from this" },
    "Starts one new goal from items in the goal's What's left.",
    ["goal", "items", "stops_after"],
    sends("startFromItems", (given) => [goal(given), taken(given, "items"), taken(given, "stops_after")]),
  )),
  act_as_me: asMove("change", sending("goals.act_as_me", { label: "Act as me on the goal", short: "Act as me" }, "Makes the goal use your GitHub connection from now on.", ["goal"], sends("goalActAsMe", (given) => [goal(given)]))),
  close_left_open: asMove("follow_up", sending("goals.close_left_open", "Close the goal's open issues as not planned", "Closes each open issue the ended goal created, as not planned.", ["goal"], sends("closeLeftOpen", (given) => [goal(given)]), {
    title: "Close the goal's open issues?",
    says: "Each is closed in its tracker as work that will not be done, with a note that its goal ended. An issue with a pull request still open is left as it is. You can reopen any of them in the tracker.",
    confirm: "Close them",
  })),
  // Two commands, since a cancel either closes the issues the goal's plan created or leaves them open.
  cancel: asMove("cancel", sending("goals.cancel", { label: "Cancel the goal", short: "Cancel goal" }, "Cancels the goal and ends the work it has not finished.", ["goal"], sends("cancelGoal", (given) => [goal(given), false]), cancelAsks(CANCEL_SAYS))),
  cancel_closing: asMove("cancel", sending(
    "goals.cancel_closing",
    "Cancel the goal and close its issues",
    "Cancels the goal, ends the work it has not finished and closes the open issues its plan created.",
    ["goal"],
    sends("cancelGoal", (given) => [goal(given), true]),
    cancelAsks(`${CANCEL_SAYS} The open issues its plan created are closed in its tracker as not planned. Issues that existed before the goal, and any with a pull request open, are left as they are.`),
  )),
  // The canceled goals a person picked on the goals' page, and the ones the last delete took away.
  delete_canceled: sending("goals.delete_canceled", "Delete canceled goals", "Deletes the canceled goals picked.", ["goals"], sends("deleteCanceledGoals", (given) => [taken(given, "goals")])),
  restore: sending("goals.restore", { label: "Bring back the deleted goals", short: "Undo the delete" }, "Brings back the canceled goals a delete took away.", ["goals"], sends("restoreGoals", (given) => [taken(given, "goals")])),
};

// The goal's forms, each a command that opens the part of the goal's page that holds it and names the sends it
// runs. A person fills the form in: the goal's own fields, edited in place, and what a held issue offers.
export const GOAL_FORMS: Command[] = [
  {
    id: "goals.settings",
    label: "Open the goal's settings",
    says: "Opens the goal's settings, where you change what the goal says and how it runs.",
    takes: ["goal"],
    changes: false,
    // pickRepos: Let Muxxy pick again, on the Change goal page, where the same settings are changed.
    names: ["patchGoal", "acceptEnrichment", "pickRepos"],
    runs: opens((given) => `/goals/${goal(given)}?tab=settings`),
  },
  {
    id: "goals.change_page",
    label: "Open the change goal page",
    says: "Opens the page where you change the goal's repos, issues and settings and save them together.",
    takes: ["goal"],
    changes: false,
    names: ["saveGoalChange"],
    runs: opens((given) => `/goals/${goal(given)}/change`),
  },
  {
    id: "goals.issues",
    label: "Show the goal's issues",
    says: "Opens the goal at its issues, where you split an issue, fix its text or choose issues that are not ready.",
    takes: ["goal"],
    changes: false,
    names: ["splitDrafts", "splitIssue", "fixDraft", "fixAccept", "chooseStatuses"],
    runs: opens((given) => `/goals/${goal(given)}?do=issues`),
  },
];
