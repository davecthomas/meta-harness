// A link to a goal's page that opens it at a need, `?need=<action>&key=<key>`: the tab the action belongs to, at
// the card of the need with that key when the tab draws one. Without a key, at the top of the tab's section
// (tabs/needMarks.tsx reads it). In a file of its own, so a card's buttons (sizing.tsx) and the need's own button
// (needActions.tsx) both build it.
export const NEED_PARAM = "need";
export const NEED_KEY_PARAM = "key";
// This need belongs to the deployment. Its row, button and command all open Models to replace.
export const REPLACE_MODEL = { label: "Replace the model", to: "/config?kind=ai_models#models-to-replace" };
export function needLink(goalId: string, action: string, key?: string | null): string {
  if (action === "replace_model") return REPLACE_MODEL.to;
  if (!goalId || !action) return `/goals/${goalId}`;
  const named = key ? `&${NEED_KEY_PARAM}=${encodeURIComponent(key)}` : "";
  return `/goals/${goalId}?${NEED_PARAM}=${encodeURIComponent(action)}${named}`;
}
