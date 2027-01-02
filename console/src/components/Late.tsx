import { DOWN_MS, useLate } from "../data";
import { Notice } from "./Notice";

// Above every page while the stream of changes is down: the pages still read again, on the store's one pace, so
// what a person reads is at most that old. It goes when the stream opens again.
export function Late() {
  if (!useLate()) return null;
  return (
    <Notice tone="quiet" p="xs" mb="md" role="status" data-testid="updates-late" action={{ none: "ends" }}>
      Live updates are down. Pages read again every {DOWN_MS / 1000} seconds.
    </Notice>
  );
}
