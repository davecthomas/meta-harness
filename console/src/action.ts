import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, refused, transmit, type Send } from "./client";
import { errorMore, errorText } from "./components/ReadFailed";
import { sent, unanswered, untilForgotten } from "./data";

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
  // Whether some sends of the press went through before one failed (PartlyDone): `next` says how many.
  partly: boolean;
  // The refusal's error code (client.ts ERROR_CODES), for a link to where it is fixed (components/Failed.tsx).
  code?: string;
  // The Advanced setting the refusal names, by key, for a sysadmin's link to its field (components/Failed.tsx).
  field?: string;
}

export interface Action {
  // Whether a press is being carried out: from the press until the answer is shown and the reads the sends
  // named have landed.
  busy: boolean;
  failed: Failure | null;
  // The control that made the press being carried out, or the last one, when several controls share this action:
  // only that control shows it is busy and why it failed, and the others wait (ActionButton). Null for a press
  // that named no control.
  by: string | null;
  // Carries out a press: `handler` runs each of its sends through `run`, so the whole handler is one busy state.
  // A second press while one is carried out does nothing. Resolves true when every send was answered. `by` names
  // the control pressed.
  act: (handler: (run: Run) => Promise<unknown> | unknown, by?: string) => Promise<boolean>;
  // Carries out a press as `act` does, and resolves why it did not do what it asked, or null once it has: for a
  // caller that tells the failure to someone else too, as a spoken conversation tells Muxxy (runCommand.ts).
  outcome: (handler: (run: Run) => Promise<unknown> | unknown, by?: string) => Promise<Failure | null>;
  clear: () => void;
}

// The failure of what stopped before it sent anything: why, and what to do next. Nothing was sent, so it says
// nothing of a change that may have been made.
export function unsent(said: string, next: string, more = ""): Failure {
  return { said, more, next, answered: true, partly: false };
}

// A failure as one text, as it reads beside a control (components/Failed.tsx): why, then what to do next. Muxxy's
// error messages are written with no final period, so one that has no end of its own gets one.
export function failureText(failure: Failure): string {
  const said = failure.said.trimEnd();
  return `${said}${/[.?!…]["”’')]?$/.test(said) ? "" : "."} ${failure.next}`;
}

// Thrown by a handler that stopped before it sent anything: `said` is why, and `next` what to do (unsent).
export class NotSent extends Error {
  constructor(public said: string, public next: string) {
    super(said);
  }
}

// Thrown by a handler that stopped part way through its sends: `stopped` is the error of the send that stopped
// it, and `next` says how many went through and what to press for the rest. Some of the sends changed things,
// so the failure never says that nothing changed. A handler throws this in place of rewriting the error's words
// (partlyDone.test.ts). When the send that stopped it got no answer, the failure also says that this send may
// have gone through.
export class PartlyDone extends Error {
  constructor(public stopped: unknown, public next: string) {
    super(errorText(stopped));
  }
}

export const NOTHING_CHANGED = "Nothing changed.";
export const CHECK_FIRST = "No answer came back, so Muxxy may have made the change anyway. The page now shows where things stand: check it before you try again.";
// After a failure that came from no described send, such as a read the handler made first or a step of its own.
// The store read nothing again, and the stream of changes still tells the page of a change Muxxy made (changes.ts).
export const SHOWS_IF_MADE = "No answer came back, so Muxxy may have made the change anyway. The page shows the change if Muxxy made it, so check it before you try again.";

// The failures after which the page read again all the send would change. A failure from anything else read
// nothing again (SHOWS_IF_MADE).
const readAgain = new WeakSet<object>();

function failure(err: unknown): Failure {
  if (err instanceof NotSent) return unsent(err.said, err.next);
  if (err instanceof PartlyDone) {
    const stopped = failure(err.stopped);
    return { ...stopped, next: stopped.answered ? err.next : `${err.next} ${stopped.next}`, answered: false, partly: true };
  }
  if (refused(err)) {
    const code = err instanceof ApiError ? err.code : "";
    const field = err instanceof ApiError ? err.fixField : "";
    return { said: errorText(err), more: errorMore(err), next: NOTHING_CHANGED, answered: true, partly: false, code, ...(field ? { field } : {}) };
  }
  const shown = !!err && typeof err === "object" && readAgain.has(err);
  return { said: errorText(err), more: errorMore(err), next: shown ? CHECK_FIRST : SHOWS_IF_MADE, answered: false, partly: false };
}

// Runs a send and shows its answer. With no answer, the store reads again all the send would change, so a part
// that shows a store's read shows which happened. When the store forgets before the answer comes (a test that
// ended), the answer changes nothing in the store that follows.
async function carry<T>(described: Send<T>, ends: AbortSignal): Promise<T> {
  ends.throwIfAborted();
  let answer: T;
  try {
    answer = await transmit(described, ends);
  } catch (err) {
    if (!refused(err) && !ends.aborted) {
      await unanswered(described.about);
      if (err && typeof err === "object") readAgain.add(err);
    }
    throw err;
  }
  if (!ends.aborted) await sent(described.about, answer);
  ends.throwIfAborted();
  return answer;
}

// What a press made while another is carried out did: nothing.
const STILL_BUSY = unsent("Muxxy is still doing the last thing you asked.", "Wait for it to finish, then try again.");

export function useAction(): Action {
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<Failure | null>(null);
  const [by, setBy] = useState<string | null>(null);
  const going = useRef(false);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => void (mounted.current = false);
  }, []);
  const outcome = useCallback(async (handler: (run: Run) => Promise<unknown> | unknown, control?: string) => {
    if (going.current) return STILL_BUSY;
    going.current = true;
    setBy(control ?? null);
    setBusy(true);
    setFailed(null);
    try {
      // A second send from this press must never run as the next person.
      const ends = untilForgotten();
      await handler((described) => carry(described, ends));
      return null;
    } catch (err) {
      const why = failure(err);
      if (mounted.current) setFailed(why);
      return why;
    } finally {
      going.current = false;
      if (mounted.current) setBusy(false);
    }
  }, []);
  const act = useCallback((handler: (run: Run) => Promise<unknown> | unknown, control?: string) => outcome(handler, control).then((why) => why === null), [outcome]);
  const clear = useCallback(() => setFailed(null), []);
  return { busy, failed, by, act, outcome, clear };
}
