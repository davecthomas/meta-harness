import { type ReactNode } from "react";
import { Button, Loader, Stack, type ButtonProps } from "@mantine/core";
import { useAction, type Action, type Run } from "../action";
import { Failed } from "./Failed";

// A button whose click sends something to a service. From the click until the page shows the result it takes no
// second click, shows a spinner and says what it is doing ("Pausing…"), so a click never looks lost and is never
// sent twice (action.ts). A failure shows under it with what to do next. A file that sends any other way is on
// data.test.tsx's list of sends not yet moved, which only shrinks.
export function ActionButton(props: ButtonProps & {
  // What the button sends, each send through `run`, and what the page does with the answer.
  run: (run: Run) => Promise<unknown> | unknown;
  // What the button says while it runs, in the present tense: "Pausing…", "Retrying…", "Saving…".
  doing: string;
  children: ReactNode;
  "aria-label"?: string;
  // The page's own useAction, when the page holds other controls back while this one is busy.
  action?: Action;
}) {
  const { run, doing, children, leftSection, disabled, action: given, ...button } = props;
  const own = useAction();
  const action = given ?? own;
  const control = (
    <Button
      {...button}
      disabled={disabled || action.busy}
      aria-busy={action.busy || undefined}
      leftSection={action.busy ? <Loader size={14} /> : leftSection}
      onClick={() => void action.act(run)}
    >
      {action.busy ? doing : children}
    </Button>
  );
  // One wrapper, failed or not, so the control is never drawn anew and keeps the keyboard's focus. With no
  // failure it makes no box of its own: the control sits in the page's row as if it had none.
  return (
    <Stack gap={4} align="flex-start" style={action.failed ? undefined : { display: "contents" }}>
      {control}
      {action.failed && <Failed failure={action.failed} />}
    </Stack>
  );
}
