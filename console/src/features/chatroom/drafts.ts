import { useState } from "react";
import { blank, type Draft } from "./Composer";

// Owned by the mounted room. Only drafts and IDs survive navigation within it, never an entry or a read.
export class Drafts {
  text = new Map<string, Draft & { root?: string }>();
  replies = new Map<string, string>();

  // Cancel closes an editor but keeps its words, even on a reply far back in a thread.
  unsent(): Set<string> {
    const roots = new Set<string>();
    for (const draft of this.text.values()) {
      if (draft.root && (draft.text || draft.why || draft.alternative || draft.evidence || draft.verdict)) roots.add(draft.root);
    }
    return roots;
  }
}

// Each editor is keyed by its target. An unchanged retry keeps the same request ID.
// start: what a new draft already says.
export function useDraft(drafts: Drafts, key: string, repo: string, root?: string, start: Partial<Draft> = {}) {
  const [draft, setDraft] = useState(() => drafts.text.get(key) ?? { ...blank(repo), ...start });
  const edit = (fields: Partial<Draft>) => {
    const next = { ...draft, ...fields, request: crypto.randomUUID() };
    drafts.text.set(key, { ...next, root });
    setDraft(next);
  };
  const clear = () => {
    if (drafts.text.get(key)?.request === draft.request) drafts.text.delete(key);
    setDraft(blank(repo));
  };
  return { draft, edit, clear };
}
