import { useEffect, useRef } from "react";

// Wins, as they happen. WINS in src/meta_harness/events/types.py is the one list of them: the event service marks each
// on the console's one stream of changes, and changes.ts tells of it here. This keeps no list of event types and asks
// the service nothing, so a new win is a line in WINS. A part that plays at wins calls useWins.

const hearing = new Set<() => void>();

// Tells the parts that follow wins that at least one came.
export function won(): void {
  for (const hear of hearing) hear();
}

// Calls `hear` at each win, while the part is shown. Wins that arrive together are told once.
export function useWins(hear: () => void): void {
  const latest = useRef(hear);
  latest.current = hear;
  useEffect(() => {
    const tell = () => latest.current();
    hearing.add(tell);
    return () => void hearing.delete(tell);
  }, []);
}
