export const ISSUE_PARAM = "issue";

// Keep the full tracker ref: a short label can name more than one issue.
export function issueAddress(goalId: string, ref: string): string {
  return `/goals/${encodeURIComponent(goalId)}?tab=work&${ISSUE_PARAM}=${encodeURIComponent(ref)}`;
}
