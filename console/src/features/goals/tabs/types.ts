// Created by the meta-harness in run t-0dc1dc0e11de:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import type { ComponentType } from "react";
import type { Goal, IssueLink as Issue, IssueProgress, LabelIssue, MhEvent, Task } from "../../../api";
import type { NeedAction } from "../needActions";

// What the goal page hands each of its tabs: the goal and what the page has read about it.
export type GoalTabProps = {
  goal: Goal & { issues: Issue[] };
  tasks: Record<string, Task>;
  // Whether the goal is still open: false once it is met or canceled.
  open: boolean;
  // Whether the person viewing it may change it now (moves.ts `change`): its fields, issues, plan and settings. False
  // once it has ended, and on another user's goal a sysadmin reads. Every control that changes the goal draws only then.
  changes: boolean;
  // Whether they may act on what it leaves (moves.ts `follow_up`): What's left's buttons.
  followUp: boolean;
  // The goal's status as the operator sees it, which tells a goal not started from one paused.
  status: string;
  // Each issue's progress, and what each task spent; null until the first read.
  progress: IssueProgress[] | null;
  // The goal's own tasks, which no issue holds: a document's review, a planning run, a plan's review.
  ownTasks?: IssueProgress[];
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
// needs: the actions of the needs (GET /v1/needs) that belong to the tab, so its mark counts them and a button
// for one opens it. needAt: the id of the element in the tab that holds them, which the page scrolls to.
// says and phrases: what the tab shows and what a person says to open it (speech/pages.ts).
export type GoalTab = { id: string; label: string; says: string; phrases: string[]; component: ComponentType<GoalTabProps>; needs?: NeedAction[]; needAt?: string };
