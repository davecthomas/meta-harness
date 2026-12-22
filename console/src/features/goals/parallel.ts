// How a goal's Parallel tasks reads: its own limit, or none. The most sandboxes at once still holds for every goal.
export function parallelLabel(own: number | null | undefined): string {
  return own ? `${own}, set for this goal` : NO_LIMIT;
}

export const NO_LIMIT = "No limit";

export const PARALLEL_HELP = "The most of this goal's tasks that run at once. Leave empty for no limit.";
