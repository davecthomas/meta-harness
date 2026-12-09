import { useCallback, useEffect, useRef, useState } from "react";
import { afterFailedChange, ApiError, transmit, type Send } from "./client";
import { errorMore, errorText } from "./components/ReadFailed";
import { sent, unanswered } from "./data";

// How a control sends something (AGENTS.md). A page describes its send in its API module and runs it through a
// control built on `useAction`: busy from the press until the page shows the result, and a failure said beside
// the control with what to do next.

// Runs one described send, inside an action.
export type Run = <T>(described: Send<T>) => Promise<T>;

// Why the last press did not do what it asked.
export interface Failure {
  // The service's reason, or what kept its answer from coming back.
  said: string;
  // What the error says of itself when it is no answer of the service's, for a Details fold.
  more: string;
  // What to do next.
  next: string;
  // Whether the service answered: a refusal changed nothing.
  answered: boolean;
}

export interface Action {
  // Whether a press is being carried out: from the press until the answer is shown and the reads the sends
  // named have landed.
  busy: boolean;
  failed: Failure | null;
  // Carries out a press: `handler` runs each of its sends through `run`, so the whole handler is one busy state.
  // A second press while one is carried out does nothing. Resolves true when every send was answered.
  act: (handler: (run: Run) => Promise<unknown> | unknown) => Promise<boolean>;
  clear: () => void;
}

// A refusal: the service answered no, so nothing changed. A timeout and a server's failure may come after the
// work was done.
const saysNo = (code: number) => code >= 400 && code < 500 && code !== 408;
const refused = (err: unknown) => err instanceof ApiError && saysNo(err.status);

export const NOTHING_CHANGED = "Nothing changed.";
export const CHECK_FIRST = "No answer came back, so Muxxy may have made the change anyway. The page now shows where things stand: check it before you try again.";

// The failures after which the page read again all the send would change. A send not yet described is not read
// again, and its failure says what it said before.
const readAgain = new WeakSet<object>();

function failure(err: unknown): Failure {
  if (refused(err)) return { said: errorText(err), more: errorMore(err), next: NOTHING_CHANGED, answered: true };
  const shown = !!err && typeof err === "object" && readAgain.has(err);
  return { said: errorText(err), more: errorMore(err), next: shown ? CHECK_FIRST : afterFailedChange(err), answered: false };
}

const run: Run = async (described) => {
  let answer;
  try {
    answer = await transmit(described);
  } catch (err) {
    // The page reads again all the send would change, so it shows which happened.
    if (!refused(err)) {
      await unanswered(described.about);
      if (err && typeof err === "object") readAgain.add(err);
    }
    throw err;
  }
  await sent(described.about, answer);
  return answer;
};

// A call site not yet moved onto useAction runs its send here. The page shows the answer as it would for a moved
// one, and the call site keeps its own busy flag and its own words for a failure. The files that call this are
// listed in data.test.tsx, and the list only shrinks.
export function notMovedSend<T>(described: Send<T>): Promise<T> {
  return run(described);
}

export function useAction(): Action {
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<Failure | null>(null);
  const going = useRef(false);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => void (mounted.current = false);
  }, []);
  const act = useCallback(async (handler: (run: Run) => Promise<unknown> | unknown) => {
    if (going.current) return false;
    going.current = true;
    setBusy(true);
    setFailed(null);
    try {
      await handler(run);
      return true;
    } catch (err) {
      if (mounted.current) setFailed(failure(err));
      return false;
    } finally {
      going.current = false;
      if (mounted.current) setBusy(false);
    }
  }, []);
  const clear = useCallback(() => setFailed(null), []);
  return { busy, failed, act, clear };
}
