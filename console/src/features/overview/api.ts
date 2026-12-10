import type { Need } from "../goals/needActions";
import { query, read, send } from "../../client";
import type { Served } from "../../said";

// One line of the Overview report: a goal and what is said of it.
export interface ReportItem {
  goal_id: string;
  goal: string;
  what?: string;
  why?: string;
}

// The planner's report on all running goals.
export interface WorkReportBody {
  headline: string;
  moving: ReportItem[];
  not_moving: ReportItem[];
  needs_you: ReportItem[];
  spend: string;
  finished: string;
  goals: number;
  written_at: string;
}

// GET /v1/overview/report: report is null before the first is written.
export interface WorkReportAnswer {
  report: WorkReportBody | null;
  written: boolean;
  // The goals have moved since the report was written, and no new one could be written yet: its words are
  // about how things were.
  stale?: boolean;
  // Whether a new report will be written soon: false when today's limit is spent or the write failed.
  coming?: boolean;
  note?: string | null;
  error?: string | null;
  // The sentence for `error`, with the error as written marked as an outside system's (said.py `fixed`).
  said?: Served | null;
  // What each goal named in the report needs now, by goal id, read from its records as the report is read:
  // the buttons for its rows.
  actions?: Record<string, GoalAction[]>;
}

// One thing a goal needs from the operator, as the action a page offers (planner/actions.py).
export interface GoalAction extends Need {
  // The need's sentence as served, so a row draws it once and keeps the rest under Details.
  said?: Partial<Served>;
  goal_id: string;
  label: string;
}

// POST /v1/overview/ask
export interface WorkAnswer {
  answer: string;
  // Served in place of an answer whose every sentence broke the text rule (said.py `not_plain`).
  said?: Served | null;
  in_record: boolean;
  // The buttons for the steps the answer suggests, each checked against its goal's records as it was given.
  actions?: SuggestedAction[];
}

// A step an answer suggests. says: for one that opens the goal's page, what the answer said to look at there.
export interface SuggestedAction extends Omit<GoalAction, "action"> {
  action: Need["action"] | "open_goal";
  goal: string;
  says?: "plan" | "goal" | "next_steps";
}

// The overview feature's calls; src/api.ts spreads them into `api`.
export const overviewApi = {
  // Read again when a new report is written, and when the work moves: a read is what asks the planner for a
  // newer report once the goals have changed.
  overviewReport: (since?: string | null) =>
    read<WorkReportAnswer>("/v1/overview/report" + query({ since }), { on: ["report", "needs", "task", "issue", "goal", "plan"] }),
  overviewAsk: (question: string, since?: string | null) =>
    send<WorkAnswer>("/v1/overview/ask", { method: "POST", body: JSON.stringify({ question, since: since ?? undefined }) }, {}),
};
