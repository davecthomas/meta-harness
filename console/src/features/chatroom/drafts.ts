import { useState } from "react";
import { blank, type Draft } from "./Composer";
import type { PostKind } from "./api";

export interface Reply {
  id: string;
  kind: PostKind;
  replace?: boolean;
}

// Owned by the mounted room. Only drafts and IDs survive navigation within it, never an entry or a read.
export class Drafts {
  text = new Map<string, Draft>();
  replies = new Map<string, Reply>();
}

// Each editor is keyed by its target. An unchanged retry keeps the same request ID.
// start: what a new draft already says.
export function useDraft(drafts: Drafts, key: string, repo: string, kind: PostKind = "message", start: Partial<Draft> = {}) {
  const [draft, setDraft] = useState(() => drafts.text.get(key) ?? { ...blank(repo, kind), ...start });
  const edit = (fields: Partial<Draft>) => {
    const next = { ...draft, ...fields, request: crypto.randomUUID() };
    drafts.text.set(key, next);
    setDraft(next);
  };
  const clear = () => {
    drafts.text.delete(key);
    setDraft(blank(repo, kind));
  };
  return { draft, edit, clear };
}
