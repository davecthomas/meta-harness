import { useState } from "react";
import { blank, type Draft } from "./Composer";

// Owned by the mounted room. Only drafts and IDs survive navigation within it, never an entry or a read.
export class Drafts {
  text = new Map<string, Draft & { root?: string }>();
  replies = new Map<string, string>();

  // A new request ID on each edit lets cleanup detect changes even in a closed editor.
  unsent(): Map<string, string[]> {
    const roots = new Map<string, string[]>();
    for (const { root, text, why, alternative, evidence, verdict, roomOnly, replaces, request } of this.text.values()) {
      if (!root || !(text || why || alternative || evidence || verdict || roomOnly || replaces?.length)) continue;
      const ids = roots.get(root) ?? [];
      ids.push(request);
      roots.set(root, ids);
    }
    return roots;
  }

  discard(deleted: string[]): void {
    const roots = new Set(deleted);
    for (const [key, draft] of this.text) {
      if (draft.root && roots.has(draft.root)) this.text.delete(key);
    }
    for (const root of roots) this.replies.delete(root);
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
