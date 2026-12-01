// Created by the meta-harness in run t-0dc1dc0e11de:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import type { ComponentType } from "react";
import type { Goal, IssueLink as Issue, IssueProgress, LabelIssue, MhEvent, Task } from "../../../api";

// What the goal page hands each of its tabs: the goal and what the page has read about it.
export type GoalTabProps = {
  goal: Goal & { issues: Issue[] };
  tasks: Record<string, Task>;
  // Whether the goal can still change: false once it is met or canceled.
  open: boolean;
  // The goal's status as the operator sees it, which tells a goal not started from one paused.
  status: string;
  // Each issue's progress, and what each task spent; null until the first read.
  progress: IssueProgress[] | null;
  spend: Record<string, number>;
  taskSteps: Record<string, MhEvent[]>;
  spentNow: number | undefined;
  // For a goal not started: its label's open issues.
  waiting: (LabelIssue & { repo: string })[] | null;
  states: { at: string; complete: boolean } | null;
  refreshed: number | null;
  refreshError: string | null;
  // Read the goal, and its issues, again.
  load: (quiet?: boolean) => Promise<void>;
  loadProgress: () => Promise<void>;
  reload: () => void;
  // Save one field of the goal. A refusal throws, for the field to show.
  saveField: (fields: Partial<Goal>) => Promise<void>;
  // Show the Spend tab.
  showSpend: () => void;
};

// One tab of the goal page. A feature adds a tab with a file of its own and one line in the registry (index.ts).
export type GoalTab = { id: string; label: string; component: ComponentType<GoalTabProps> };
