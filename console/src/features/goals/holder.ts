// The goal that holds an issue, as the planner names it: a goal's id, or "system" for a System health goal the
// reader may not see (owners.named_goal). That one is named in words and never linked: it has no page for them.
export const SYSTEM_HOLDER = "system";

export const isSystemHolder = (holder: string | null | undefined) => holder?.toLowerCase() === SYSTEM_HOLDER;

// The holder in a sentence: "goal g-1", or "a System health goal".
export const holderName = (holder: string) => (isSystemHolder(holder) ? "a System health goal" : `goal ${holder}`);

// The holder in a table cell, short: the goal's id, or "a System health goal".
export const holderLabel = (holder: string) => (isSystemHolder(holder) ? "a System health goal" : holder);
