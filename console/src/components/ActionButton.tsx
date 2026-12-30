import { useId, type ReactNode } from "react";
import { Button, Loader, Stack, type ButtonProps } from "@mantine/core";
import { useMayChange } from "../access";
import { useAction, type Action, type Run } from "../action";
import { Failed } from "./Failed";

// A button whose click sends something to a service. From the click until the page shows the result it takes no
// second click, shows a spinner and says what it is doing ("Pausing…"), so a click never looks lost and is never
// sent twice (action.ts). A failure shows under it with what to do next. data.test.tsx fails a file that runs a
// described send any other way. On a thing the viewer can only read (access.ts Holds), it is not drawn.
export function ActionButton(props: ButtonProps & {
  // What the button sends, each send through `run`, and what the page does with the answer.
  run: (run: Run) => Promise<unknown> | unknown;
  // What the button says while it runs, in the present tense: "Pausing…", "Retrying…", "Saving…".
  doing: string;
  children: ReactNode;
  "aria-label"?: string;
  // The page's own useAction, when the page holds other controls back while this one is busy. Several buttons
  // may share it: only the one pressed shows that it is busy and why it failed, and the others wait.
  action?: Action;
  // Whether what a press began is still going after its answer, as the page's own read says: the button stays busy.
  going?: boolean;
}) {
  const { run, doing, children, leftSection, disabled, action: given, going = false, ...button } = props;
  const me = useId();
  const own = useAction();
  const action = given ?? own;
  const drawn = useMayChange();
  // A press the page made itself names no control, so every button sharing the action shows it.
  const mine = action.by === null || action.by === me;
  const busy = going || (action.busy && mine);
  const failed = mine ? action.failed : null;
  if (!drawn) return null;
  const control = (
    <Button
      {...button}
      disabled={disabled || going || action.busy}
      aria-busy={busy || undefined}
      leftSection={busy ? <Loader size={14} /> : leftSection}
      onClick={() => void action.act(run, me)}
    >
      {busy ? doing : children}
    </Button>
  );
  // One wrapper, failed or not, so the control is never drawn anew and keeps the keyboard's focus. With no
  // failure it makes no box of its own: the control sits in the page's row as if it had none.
  return (
    <Stack gap={4} align="flex-start" style={failed ? undefined : { display: "contents" }}>
      {control}
      {failed && <Failed failure={failed} />}
    </Stack>
  );
}
