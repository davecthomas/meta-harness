import type { Need } from "../goals/needActions";
import { listed, read, send, shows } from "../../client";
import { utcDayAfter } from "../../clock";
import type { Served } from "../../said";
import type { InformItem, ServerNeed } from "./needsYou";

// The planner supplies each reference separately. Never guess what a number in the text refers to.
export type ActivityPart = string | { kind: "goal" | "task" | "issue" | "pr"; id: string; label: string; goal_id?: string };
interface Entry { id: string; at: string; action: string; line: ActivityPart[]; context: ActivityPart[] }
interface Feed { items: Entry[] }

export interface WorkCounts {
  open_goals: number;
  open_prs: number | null;
  created_prs: number | null;
  unverified_open?: number;
  unverified_created?: number;
}
interface ActiveAccounts {
  since: string;
  count: number;
  users: (WorkCounts & { user: string; last_at: string })[];
  totals: WorkCounts;
}

// GET /v1/overview/spend-today: what every task spent today (UTC), and the five tasks that cost the most. The
// report's facts carry the same figure, from the same function (overview.py `tasks_spent_today`).
export interface SpendToday {
  day: string;
  spent_usd: string;
  top_usd?: string;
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
  // The newest entries of the last 24 hours. Activity.tsx drops each one as it turns a day old.
  overviewActivity: () =>
    read<Feed>("/v1/overview/activity?limit=10", {
      on: ["goal", "task", "issue", "plan", "needs"],
    }, (answer: Feed) => ({ items: listed<Entry>(answer, "items") })),
  activeAccounts: () =>
    read<ActiveAccounts>("/v1/sysadmin/users/activity?window=24h", {
      on: ["user_activity"],
      every: {
        ms: 60_000,
        why: "only the planner can count again as work turns a day old, and no event says what a model call outside a run cost",
      },
    }, (answer: ActiveAccounts) => {
      // A planner from before this deploy can return the whole chart. It has no rolling counts.
      if (!answer?.totals || !Array.isArray(answer.users)) throw new Error("Muxxy is being updated.");
      return answer;
    }),
  // A finished run is a change to spend, and reads it again. So does the end of the day it counts, when the figure
  // starts again at 0.
  spendToday: () =>
    read<SpendToday>("/v1/overview/spend-today", { on: ["spend"], until: (today) => utcDayAfter(today.day) }),
  overviewAsk: (question: string) =>
    send<WorkAnswer>("/v1/overview/ask", { method: "POST", body: JSON.stringify({ question }) }, {}),
};
