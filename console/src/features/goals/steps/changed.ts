// Created by the meta-harness in run t-c6a75019b11a:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import type { Goal } from "../../../api";
import { valuesOf, type GoalForm, type Values } from "./useGoalForm";

// Which steps hold values that differ from a goal's, and whether any value does (the title counts too).
export interface Changes {
  where: boolean;
  made: boolean;
  runs: boolean;
  any: boolean;
}

const same = (a: unknown, b: unknown): boolean => JSON.stringify(a) === JSON.stringify(b);
const sameSet = (a: string[], b: string[]): boolean => same([...a].sort(), [...b].sort());
// A budget typed as "5" and one read as 5 are the same amount.
const sameAmount = (a: string | number, b: string | number): boolean => String(a) === String(b);

// What the form holds against what the goal saved. The description is in the step that shows it: step 3 for a
// goal described in words, step 4 for any other start. The label is in step 3, or under More in step 4 for a
// start that is not issues or a watch.
export function changesOf(form: GoalForm, goal: Goal): Changes {
  const was: Values = valuesOf(goal);
  const { source } = form;
  const statementHere = source === "describe" ? "made" : "runs";
  const labelHere = source === "issues" || source === "watch" ? "made" : "runs";
  const where = !sameSet(form.chosen, was.chosen) || form.tracker !== was.tracker || !same(form.trackerSettings, was.trackerSettings);
  const flags = {
    made: form.refs.length > 0 || form.drop.length > 0 || form.text !== was.text || !same(form.spec, was.spec) || form.createEpic !== was.createEpic || form.planOnly !== was.planOnly || form.stopAfter !== was.stopAfter,
    runs:
      form.autonomy !== was.autonomy ||
      form.reviews !== was.reviews ||
      !sameAmount(form.budget, was.budget) ||
      !sameAmount(form.overage, was.overage) ||
      !sameAmount(form.priority, was.priority) ||
      !sameAmount(form.parallel, was.parallel) ||
      !same(form.startAfter, was.startAfter),
  };
  if (form.statement !== was.statement) flags[statementHere] = true;
  if (form.label !== was.label) flags[labelHere] = true;
  return { where, ...flags, any: where || flags.made || flags.runs || form.title !== was.title };
}
