import type { Need } from "../goals/needActions";
import { listed, query, read, send, shows } from "../../client";
import type { Served } from "../../said";
import type { InformItem, ServerNeed } from "./needsYou";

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
  // The Advanced setting the note names, such as the Overview's daily cap: a sysadmin sees a link to its field.
  fix_field?: string | null;
  error?: string | null;
  // The sentence for `error`, with the error as written marked as an outside system's (said.py `fixed`).
  said?: Served | null;
  // What each goal named in the report needs now, by goal id, read from its records as the report is read:
  // the buttons for its rows.
  actions?: Record<string, GoalAction[]>;
}

// GET /v1/overview/spend-today: what every task spent today (UTC), and the five tasks that cost the most. The
// report's facts carry the same figure, from the same function (overview.py `tasks_spent_today`).
export interface SpendToday {
  day: string;
  spent_usd: string;
  top: { task_id: string; spent_usd: string }[];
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

// GET /v1/needs: what needs the operator, what an outside system holds, and, for a sysadmin, what Muxxy did on
// its own (informs). needsYou.ts draws it.
export type NeedsServed = { needs: ServerNeed[]; waiting?: ServerNeed[]; informs?: InformItem[] };

// The planner serves what needs the operator and, apart, what an outside system holds (needs.py): the console
// sorts nothing itself. Read in view or not, since a new item notifies the person. Every change to the list is an
// event that names the needs, or a change of configuration, which System health's needs read. So it has no pace.
const NEEDS = read<NeedsServed>(
  "/v1/needs",
  { on: ["needs", "config"], always: true },
  (r: NeedsServed) => ({ needs: listed<ServerNeed>(r, "needs"), waiting: r.waiting ?? [], informs: r.informs ?? [] }),
);

// The items of `served` whose keys are not in `keys`.
const without = (served: NeedsServed, keys: string[]): NeedsServed => ({ ...served, informs: (served.informs ?? []).filter((i) => !keys.includes(i.key)) });

// The overview feature's calls; src/api.ts spreads them into `api`.
export const overviewApi = {
  needs: () => NEEDS,
  // Marks informing items read, so they leave the Inbox. The planner keeps the mark before it answers, so the
  // answer takes them out of the list at once, and a read that left before the answer is not shown.
  markInformsRead: (keys: string[]) =>
    send<{ read: number }>(
      "/v1/sysadmin/informs/read",
      { method: "POST", body: JSON.stringify({ keys }) },
      { shows: shows(NEEDS, (_marked: { read: number }, now: NeedsServed | null) => (now ? without(now, keys) : null)) },
    ),
  // Read again when a new report is written, and when the work moves: a read is what asks the planner for a
  // newer report once the goals have changed.
  overviewReport: (since?: string | null) =>
    read<WorkReportAnswer>("/v1/overview/report" + query({ since }), { on: ["report", "needs", "task", "issue", "goal", "plan"] }),
  // A finished run is a change to spend, and reads it again.
  spendToday: () =>
    read<SpendToday>("/v1/overview/spend-today", {
      on: ["spend"],
      every: { ms: 5 * 60_000, why: "the UTC day turns with no event, and the figure starts again at 0" },
    }),
  overviewAsk: (question: string, since?: string | null) =>
    send<WorkAnswer>("/v1/overview/ask", { method: "POST", body: JSON.stringify({ question, since: since ?? undefined }) }, {}),
};
