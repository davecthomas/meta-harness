import type { MhEvent } from "../../api";
import type { LaneRun } from "./api";

// What a planning run's page reads besides its steps' events: the tasks it drafts, its decision on each issue it was
// given, the plan's summary, and the planner's work once the run ends, which names the run (planner/planning.py). The
// reads and searches of the run come too: they make its first step. Read only for a planning run, which is short.
export const PLANNING_EVENTS = ["issue_drafted", "issue_planned", "plan_summarized", "issue_sized", "plan_saved", "tool_call", "writing_checked"];

// What the page calls each of the Planner's runs: one that plans, or the review of its plan.
export const PLANNER_RUNS: Record<LaneRun["kind"], string> = { plan: "Planning run", plan_review: "Plan review" };

// What a task calls its run when it is one of the Planner's, from its task_created event. Null for any other task, and
// for the review of a goal's document (planner/document_review.py), which plans no issue.
export function plannerRun(made: { task_type?: unknown; external_ref?: unknown }): string | null {
  const ref = String(made.external_ref ?? "");
  if (made.task_type !== "plan" || ref.startsWith("document-review")) return null;
  return PLANNER_RUNS[ref.startsWith("plan-review") ? "plan_review" : "plan"];
}

// A task the planning run drafted, as its card on the task's page shows it.
export interface DraftCard {
  draftId: string;
  title: string;
  repo: string;
  // What it waits on: another drafted task by its title, an issue as the run wrote it.
  waitsOn: string[];
  // Its size once Muxxy sized it: small, medium or large.
  size?: string;
  reasons: string[];
}

const inOrder = (events: MhEvent[]) => [...events].sort((a, b) => a.position - b.position);

// The draft an issue_sized event sized: its ref is draft:<goal>:<draft id>. "" for an issue's sizing.
export function sizedDraft(ref: unknown): string {
  const text = String(ref ?? "");
  return text.startsWith("draft:") ? text.slice(text.lastIndexOf(":") + 1) : "";
}

// The tasks the run drafted, in the order it first drafted each one. A draft it wrote again keeps its place and
// takes its new words; a size is the newest one Muxxy gave it.
export function drafted(events: MhEvent[]): DraftCard[] {
  const cards = new Map<string, DraftCard>();
  for (const e of inOrder(events)) {
    const p = e.payload ?? {};
    if (e.event_type === "issue_drafted" && p.draft_id) {
      const id = String(p.draft_id);
      const before = cards.get(id);
      const waits = Array.isArray(p.depends_on) ? p.depends_on.map(String) : [];
      cards.set(id, { draftId: id, title: String(p.title ?? id), repo: String(p.repo ?? ""), waitsOn: waits, size: before?.size, reasons: before?.reasons ?? [] });
    } else if (e.event_type === "issue_sized") {
      const card = cards.get(sizedDraft(p.ref));
      if (card) cards.set(card.draftId, { ...card, size: String(p.size ?? ""), reasons: Array.isArray(p.reasons) ? p.reasons.map(String) : [] });
    }
  }
  const titles = new Map([...cards.values()].map((c) => [c.draftId, c.title]));
  return [...cards.values()].map((c) => ({ ...c, waitsOn: c.waitsOn.map((w) => titles.get(w) ?? w) }));
}

// How the plan reaches the goal, what it leaves out and what is for after it ships, as the run last wrote them. Null before it does.
export function summarized(events: MhEvent[]): { summary: string; gaps: string[]; notes: string[] } | null {
  const last = inOrder(events).filter((e) => e.event_type === "plan_summarized").at(-1);
  if (!last) return null;
  const p = last.payload ?? {};
  return { summary: String(p.summary ?? ""), gaps: Array.isArray(p.gaps) ? p.gaps.map(String) : [], notes: Array.isArray(p.notes) ? p.notes.map(String) : [] };
}

// The plan version Muxxy saved from this task's run. Null until it is saved.
export function saved(events: MhEvent[]): { goalId: string; version: number } | null {
  const last = inOrder(events).filter((e) => e.event_type === "plan_saved").at(-1);
  return last ? { goalId: String(last.payload?.goal_id ?? ""), version: Number(last.payload?.version ?? 0) } : null;
}

// What a saved plan does with the work. decisions: the run's own, on each issue it was given. A run that decided on one
// issue says whether that issue stays whole. Any other says how many tasks its plan adds.
export function savedWords(decisions: string[], tasks: number): string {
  const one = decisions.length === 1 ? decisions[0] : "";
  if (one === "keep" && !tasks) return "Kept as one change";
  if (one === "split" && tasks > 1) return `Split into ${tasks} issues`;
  return tasks ? `${tasks} ${tasks === 1 ? "task" : "tasks"}` : "No new tasks";
}

// What a planning run read and searched before it drafted its first task, in a few words.
export function lookedWords(files: number, searches: number): string {
  const parts = [files ? `${files} ${files === 1 ? "file" : "files"} read` : "", searches ? `${searches} ${searches === 1 ? "search" : "searches"}` : ""];
  return parts.filter(Boolean).join(", ");
}

// How far Muxxy got in sizing the run's tasks, and how many came back too large.
export function sizedWords(sized: number, of: number, large: number): string {
  const count = of ? `${sized} of ${of} ${of === 1 ? "task" : "tasks"} sized` : `${sized} sized`;
  return large ? `${count}, ${large} too large` : count;
}
