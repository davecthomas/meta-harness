// Created by the meta-harness in run t-0ff127c94650:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { useCallback, useRef } from "react";
import { useAction } from "../../action";
import type { Send } from "../../client";

// Runs a described send as an action and gives its answer back, for a caller that shows a refusal itself, such as
// a field saved in place. The control that asked is busy until the page shows the result. Sends from one place
// go one after another: a second waits for the first, so a quick second edit is saved and not dropped.
export function useSent(): { busy: boolean; send: <T>(described: Send<T>) => Promise<T> } {
  const { busy, act } = useAction();
  const chain = useRef<Promise<unknown>>(Promise.resolve());
  const send = useCallback(
    <T,>(described: Send<T>): Promise<T> => {
      const turn = chain.current.then(async () => {
        let answer: T | undefined;
        let refusal: { err: unknown } | null = null;
        await act(async (run) => {
          try {
            answer = await run(described);
          } catch (err) {
            refusal = { err };
            throw err;
          }
        });
        if (refusal) throw (refusal as { err: unknown }).err;
        return answer as T;
      });
      chain.current = turn.then(
        () => undefined,
        () => undefined,
      );
      return turn;
    },
    [act],
  );
  return { busy, send };
}
