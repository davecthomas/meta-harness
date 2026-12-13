import { useCallback } from "react";
import { useNavigate } from "react-router-dom";
import { unsent, useAction, type Action, type Failure } from "./action";
import { described, type Command, type Given } from "./commands";

// How a caller with no button of the command's own runs one: the command palette (components/CommandPalette.tsx)
// and a spoken conversation (features/speech/TalkButton.tsx). Both open a page, run a send through useAction, so its
// answer shows on every page, and do what the console does itself through this one hook. A command's question is
// the caller's to ask, before it runs the command.
export interface CommandRunner extends Action {
  // Opens an address: a page of the console in this tab, and one outside it, such as an issue in its tracker, in a
  // new tab.
  open: (to: string) => void;
  // Runs a command with what it takes, and resolves why it did not happen, or null once it has. A send is under
  // way until the page shows its answer (`busy`).
  runCommand: (command: Command, given?: Given) => Promise<Failure | null>;
}

const outside = (to: string) => /^https?:/.test(to);
const NO_NEW_TAB = unsent("That opens outside Muxxy, and the browser opens a new tab only when you press a button.", "Press its button on the page.");

// pressed: whether a press makes each run. The browser blocks a new tab that no press opened and does not say so, so
// a run that no press made opens nothing outside the console and says why.
export function useCommandRunner({ pressed = true }: { pressed?: boolean } = {}): CommandRunner {
  const navigate = useNavigate();
  const action = useAction();
  const { outcome } = action;
  const open = useCallback((to: string) => void (outside(to) ? window.open(to, "_blank", "noopener") : navigate(to)), [navigate]);
  const runCommand = useCallback(
    async (command: Command, given: Given = {}) => {
      const runs = command.runs;
      if ("does" in runs) return runs.does(), null;
      if ("page" in runs) {
        const to = runs.page(given);
        if (outside(to) && !pressed) return NO_NEW_TAB;
        return open(to), null;
      }
      const sends = described(command, given);
      return outcome((send) => send(sends));
    },
    [open, outcome, pressed],
  );
  return { ...action, open, runCommand };
}
