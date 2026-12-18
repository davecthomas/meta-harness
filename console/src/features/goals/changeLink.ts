// Created by the meta-harness in run t-d1e597046c17:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

// The path of a goal's Change goal page, open at one of its steps: 1 source, 2 where (repos), 3 its composition,
// 4 how it runs. ChangeGoalPage reads the step from `?step=N` and the field to show and focus from `&field=name`
// (a field name RunsStep uses: budget, label, priority, parallel, autonomy).
export type ChangeStep = 1 | 2 | 3 | 4;

export function changeLink(goalId: string, step: ChangeStep, field?: string): string {
  return `/goals/${goalId}/change?step=${step}${field ? `&field=${encodeURIComponent(field)}` : ""}`;
}
