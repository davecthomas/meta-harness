import { query, read, type Kind } from "../../client";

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
  // A new one is being written in the background: the store reads again until it is there.
  writing?: boolean;
  goals?: number;
}

// A kind of reader a narrative can be written for, from the planning configuration.
export interface Persona {
  id: string;
  label: string;
}

// How often a narrative is read while the planner writes it.
export const WRITING_MS = 2500;

// What a narrative is written from: where the goals' tasks, issues and plans stand. A read after one of them
// changes is what asks the planner to write it again. A narrative written is `narrative_written`, a report.
const WORK: Kind[] = ["report", "task", "issue", "goal", "plan"];

// While the planner writes a narrative, its read on a pace. A write that fails sends no event: only the next read
// says why, so without a pace the page would say it is being written until something else changed.
const writing = { ms: WRITING_MS, why: "a narrative whose write fails sends no event, and only the next read says why" };

// The narratives feature's reads; src/api.ts spreads them into `api`.
export const narrativesApi = {
  narrativePersonas: () => read<{ personas: Persona[]; enabled: boolean }>("/v1/overview/personas", { on: ["config"] }),
  // A goal's narrative for one reader, or, with no goal, the one across the running goals on the Overview.
  // paced: the answer said it is being written.
  narrative: (goalId: string | null, persona: string, paced = false) =>
    read<NarrativeRead>(
      (goalId ? `/v1/goals/${goalId}/narrative` : "/v1/overview/narrative") + query({ persona }),
      { on: WORK, goal: goalId ?? undefined, every: paced ? writing : undefined },
    ),
};
