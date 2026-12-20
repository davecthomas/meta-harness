import { query, read, type Kind } from "../../client";
import type { Data } from "../../data";

// A narrative as the planner serves it (planner/narratives.py): stored, and written again only when what it
// is about has changed.
export interface NarrativeRead {
  persona: string;
  label: string;
  text: string;
  written_at: string | null;
  // Older than what it is about: it could not be written again just now, and `why` says so.
  stale: boolean;
  why: string;
  // The Advanced setting `why` names, when a sysadmin's setting stopped a new one: a sysadmin sees a link to it.
  fix_field?: string;
  // A new one is being written in the background: the store reads again until it is there.
  writing?: boolean;
  goals?: number;
}

// A kind of reader a narrative can be written for, from the planning configuration.
export interface Persona {
  id: string;
  label: string;
}

// How often a read is made while the planner writes its answer in the background: a narrative, or a goal's next
// steps (goals/api.ts).
export const WRITING_MS = 2500;

// The pace of such a read. A write that fails sends no event: only the next read says why, so without a pace the
// page would say it is being written until something else changed.
export const WRITING = { ms: WRITING_MS, why: "a write that fails sends no event, and only the next read says why" };

// Whether the planner is still writing what a read shows: its last answer said so, and its last read did not fail.
// A failed read shows why, and the store reads it again later by itself. A read on the pace would ask for a new
// write, a model call, every few seconds.
export function beingWritten(shown: Data<{ writing?: boolean }>): boolean {
  return !!shown.data?.writing && !shown.error;
}

// What a narrative is written from: where the goals' tasks, issues and plans stand. A read after one of them
// changes is what asks the planner to write it again. A narrative written is `narrative_written`, a report.
const WORK: Kind[] = ["report", "task", "issue", "goal", "plan"];

// The narratives feature's reads; src/api.ts spreads them into `api`.
export const narrativesApi = {
  narrativePersonas: () => read<{ personas: Persona[]; enabled: boolean }>("/v1/overview/personas", { on: ["config"] }),
  // A goal's narrative for one reader, or, with no goal, the one across the running goals on the Overview.
  // paced: it is being written (beingWritten).
  narrative: (goalId: string | null, persona: string, paced = false) =>
    read<NarrativeRead>(
      (goalId ? `/v1/goals/${goalId}/narrative` : "/v1/overview/narrative") + query({ persona }),
      { on: WORK, goal: goalId ?? undefined, every: paced ? WRITING : undefined },
    ),
};
