import type { ButtonProps } from "@mantine/core";
import type { Action, Run } from "../action";
import { buttonLabel, described, type Answer, type Given, type SendName, type Sends } from "../commands";
import { ActionButton } from "./ActionButton";
import { ConfirmButton } from "./ConfirmButton";

// The button for a command that sends (commands.ts), with what the command takes given. It shows the command's
// button words (buttonLabel) and runs the command's send, so a page names no send of its own and the palette, the page and any other
// caller run one thing. A command that asks first opens its question (ConfirmButton), and any other runs at the
// press (ActionButton). Either way the send goes through the control's useAction: busy until the page shows
// the result, and a failure beside the control with what to do next.
export function CommandButton<K extends SendName>(props: ButtonProps & {
  command: Sends<K>;
  // What the command takes: the goal, the issue and the like.
  given: Given;
  // The words this button shows, when its place gives it others than the command's: a count ("Plan again (2
  // left)"), or the label the planner serves for it.
  label?: string;
  // What the button says while it runs, in the present tense: "Pausing…". A command that asks first shows its
  // question's button busy instead.
  doing?: string;
  // What the page does with the answer, once the send is answered.
  onDone?: (answer: Answer<K>) => Promise<unknown> | unknown;
  // The page's own useAction, when the page holds other controls back while this one is busy (ActionButton).
  action?: Action;
  "aria-label"?: string;
  "data-testid"?: string;
}) {
  const { command, given, label, doing, onDone, action, ...button } = props;
  const shown = label ?? buttonLabel(command);
  const run = async (send: Run) => {
    const answer = await send(described(command, given));
    await onDone?.(answer);
  };
  const asks = command.asks;
  if (asks) return <ConfirmButton {...button} label={shown} title={asks.title} says={asks.says} confirm={asks.confirm} cancel={asks.cancel} onConfirm={run} />;
  return (
    <ActionButton {...button} action={action} doing={doing ?? shown} run={run}>
      {shown}
    </ActionButton>
  );
}
