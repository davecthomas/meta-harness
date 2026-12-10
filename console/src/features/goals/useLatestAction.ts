// Created by the meta-harness in run t-0ff127c94650:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { useCallback, useRef } from "react";
import { useAction, type Run } from "../../action";

type Job = (run: Run) => Promise<unknown> | unknown;

// A send that the form starts for itself, as the person types. An action takes one press at a time, so a start
// while another is on its way takes a free action of its own: the older answer is for the job's own check to drop.
// With all of them busy, the latest start waits for the first to end. Each send runs through `useAction`, and
// the job handles its own answer and failure. `busy` says one is on its way.
export function useLatestAction(): { busy: boolean; start: (job: Job) => void } {
  const slots = [useAction(), useAction(), useAction()];
  const taken = useRef<boolean[]>(slots.map(() => false));
  const waiting = useRef<Job | null>(null);
  const acts = slots.map((slot) => slot.act);
  const actsRef = useRef(acts);
  actsRef.current = acts;
  const start = useCallback((job: Job) => {
    const free = taken.current.indexOf(false);
    if (free < 0) {
      waiting.current = job;
      return;
    }
    taken.current[free] = true;
    void actsRef.current[free](job).finally(() => {
      taken.current[free] = false;
      const next = waiting.current;
      waiting.current = null;
      if (next) start(next);
    });
  }, []);
  return { busy: slots.some((slot) => slot.busy), start };
}
