// Created by the meta-harness in run t-af8b49f3ca81:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

// What a name on the everyday pages means, for the "i" beside it (LabelTip, Facts and DataTable draw it). Each
// tip is written once here, so a label that shows on more than one page says the same thing on each. Tips are one
// or two short sentences in plain words.

import type { Stage } from "../../api";

export const TIPS = {
  // A goal and its pages.
  repos: "The repositories this goal changes. Each task works in one of them.",
  issuesFrom: "Where the goal gets its issues: the tracker it reads, and the label if it has one.",
  autonomy: "How much Muxxy does before it asks you. Chill asks the most and YOLO asks the least.",
  budget: "The most the goal should spend. The goal stops when it spends the budget plus the allowed overage.",
  overage: "How far over the budget the goal may go before it stops, as a percent of the budget. 0 stops at the budget.",
  label: "Issues with this label in the tracker join the goal. Issues that get the label later join too, until the goal is met. A goal that watches its label keeps taking them.",
  cost: "What the goal has spent so far on its tasks, reviews and fixes.",
  stopAfter: "Muxxy takes the goal up to the stage you pick. Further right, Muxxy does more. A goal that stops before Build offers the next stage on its page.",

  // The board and its cards.
  needsAttention: "Issues that wait for you or have a problem. Each card has the button that fixes it.",
  stopped: "Issues Muxxy no longer works on, because their task failed or you set them aside.",
  canceled: "Issues whose task someone canceled, or the goal's Cancel ended.",
  size: "How big the planner judges this issue. A big issue is more likely to need splitting.",
  missing: "The issue lacks something Muxxy needs to check its work. Add it in the tracker.",
  acceptanceChecks: "Commands that must pass before the task counts as done.",

  // A task's page and its tabs.
  turns: "One turn is one step the agent takes: a model reply, then the tools it uses.",
  turnsAndSpend: "Turns are the agent's steps. Spend is what the runs have cost so far.",
  runs: "Each time an agent worked on this task, with the model it used.",
  ownRuns: "Runs that did the work of the task itself.",
  reviews: "Runs that review the task's pull request.",
  fixes: "Runs that fix problems a review or a check found.",
  kind: "What the run was for: the task's own work, a review or a fix.",
  tokensIn: "Text Muxxy sends to the model. You pay for each token.",
  cached: "Input the model had already read. It costs less.",
  tokensOut: "Text the model writes back. You pay for each token.",
  usualTime: "How long this check usually takes. Compare it with Time to spot a slow run.",
  completed: "When the task reached its final status.",
  whoWrote: "Whether a person, Muxxy or a model wrote each post it made on the tracker or the code host.",

  // The Tasks list.
  issueState: "The issue's state in the tracker, such as open or closed.",
  runningTime: "How long the task has been running.",
  waitsOn: "Issues that must close before this one starts.",
} as const;

// What each stage does, for Stop after's tip: one sentence for each stage the goal's type offers (stopAfterTip).
const STOP_TIPS: Record<Stage, string> = {
  review: "Review shows what Muxxy found in the document.",
  improve: "Improve fixes the document in a pull request.",
  plan: "Plan makes the issues and builds nothing.",
  comment: "Comment posts Muxxy's review on the pull request and changes nothing.",
  build: "Build makes the issues and builds them.",
  merge: "Merge also has Muxxy merge each pull request once its checks and review pass, whatever the goal's autonomy.",
};
// A stage a goal type names its own way (said.TYPE_STAGE_LABELS) says what it does its own way too.
const TYPE_STOP_TIPS: Partial<Record<string, Partial<Record<Stage, string>>>> = {
  pull_request: {
    comment: "Review and comment posts one review on the pull request and pushes nothing to it.",
    build: "Review, comment, and fix also fixes what its checks and review find, then leaves the merge to you.",
  },
};

// What stopping after one stage does, for a goal type that may say it its own way.
export const stopTip = (stage: Stage, type?: string | null): string => TYPE_STOP_TIPS[type ?? ""]?.[stage] ?? STOP_TIPS[stage];

// Stop after's tip: what picking a stage does, and what each stage offered does. type: the goal type, for a stage it
// says its own way.
export const stopAfterTip = (stages: readonly Stage[], type?: string | null): string => [TIPS.stopAfter, ...stages.map((stage) => stopTip(stage, type))].join(" ");
