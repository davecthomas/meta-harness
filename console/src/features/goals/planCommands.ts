import { opens, sending, sends, taken, type Asks, type Command, type Given } from "../../commands";
import { asMove } from "./goalCommands";

// What a person does with a goal's plan, each as a command (see goalCommands.ts).

const goal = (given: Given) => taken(given, "goal");

const THEN_STARTS = "Then the goal starts, and each task produces a pull request.";
const approveAsks = (says: string): Asks => ({ title: "Approve the plan", says: `${says} ${THEN_STARTS}`, confirm: "Approve and start" });

// The plan's page. It is no navigation entry, so it declares its command here. Its forms edit the plan, dismiss
// a gap or a review's finding, and set whether a second model reviews the plan.
export const OPEN_PLAN: Command = {
  id: "goals.plan",
  label: "Open the plan",
  says: "Opens the goal's plan.",
  takes: ["goal"],
  changes: false,
  names: ["savePlan", "dismissPlanGap", "dismissPlanFinding", "setPlanReview"],
  runs: opens((given) => `/goals/${goal(given)}/plan`),
};

// Each changes the goal's plan, so each goes under the goal's `change` move (goalCommands.ts asMove).
export const PLAN = {
  // Two commands, since an approval either adds the plan's new tasks to the goal's tracker or keeps them in Muxxy.
  approve: asMove("change", sending(
    "goals.approve",
    "Approve the plan",
    "Approves the plan and starts the goal, adding its new tasks to the goal's tracker as issues.",
    ["goal"],
    sends("approvePlan", (given) => [goal(given), true]),
    approveAsks("The plan's new tasks become issues in the goal's tracker, if it has one."),
  )),
  approve_untracked: asMove("change", sending(
    "goals.approve_untracked",
    "Approve the plan, keeping new tasks in Muxxy",
    "Approves the plan and starts the goal, with its new tasks kept in Muxxy alone.",
    ["goal"],
    sends("approvePlan", (given) => [goal(given), false]),
    approveAsks("The plan's new tasks exist only in Muxxy, and nothing is written to the goal's tracker."),
  )),
  // words: a note for the planner on what to do differently. Left out, it plans again with no note.
  replan: asMove("change", sending("goals.replan", { label: "Plan the goal again", short: "Plan again" }, "Asks the planner for a new plan, which replaces this one.", { takes: ["goal"], may: ["words"] }, sends("replan", (given) => [goal(given), given.words ?? ""]), {
    title: "Plan the goal again",
    says: "The new plan replaces this one. Running tasks carry on, and no new task starts until you approve the new plan.",
    confirm: "Plan again",
  })),
  review: asMove("change", sending("goals.review_plan", "Review the plan", "Has a second model review the plan as it stands now.", ["goal"], sends("reviewPlan", (given) => [goal(given)]))),
  fix_findings: asMove("change", sending("goals.fix_findings", "Fix the plan's findings", "Sends the planner back for the review's open findings that block the plan.", ["goal"], sends("fixFindings", (given) => [goal(given)]))),
  accept_fix: asMove("change", sending("goals.accept_fix", { label: "Update the plan with the planner's fix", short: "Update the plan" }, "Makes the planner's fix the plan's next version.", ["goal"], sends("acceptFix", (given) => [goal(given)]), {
    title: "Update the plan with the planner's fix?",
    says: "The fix becomes the plan's next version. You still approve the plan before any task runs.",
    confirm: "Accept",
  })),
  dismiss_fix: asMove("change", sending("goals.dismiss_fix", { label: "Dismiss the planner's fix", short: "Dismiss" }, "Leaves the planner's fix behind, so the plan stands as it is.", ["goal"], sends("dismissFix", (given) => [goal(given)]))),
  // The issue is one of no goal that the plan's tasks wait on. Neither starts a planning run.
  add_waited: asMove("change", sending("goals.add_waited", { label: "Add the issue the plan waits for", short: "Add it to this goal" }, "Adds an issue the plan's tasks wait for to the goal, so the goal does it first.", ["goal", "issue"], sends("addWaited", (given) => [goal(given), taken(given, "issue")]))),
  start_without: asMove("change", sending("goals.start_without", { label: "Start without the issue the plan waits for", short: "Start without it" }, "Starts the plan's tasks without an issue they wait for.", ["goal", "issue"], sends("startWithout", (given) => [goal(given), taken(given, "issue")]))),
  undo_fix: asMove("change", sending("goals.undo_fix", { label: "Undo the planner's fix", short: "Undo the fix" }, "Puts back the plan the planner's fix replaced.", ["goal"], sends("undoFix", (given) => [goal(given)]))),
};
