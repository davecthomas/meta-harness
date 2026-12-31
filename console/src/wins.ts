import { useEffect, useRef } from "react";

// Wins, as they happen: a goal met, or a pull request merged. The event service marks each on the console's one stream
// of changes (WINS in src/meta_harness/events/types.py), and changes.ts tells of it here. This keeps no list of event
// types and asks the service nothing.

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
