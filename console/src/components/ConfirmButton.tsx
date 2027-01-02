import { useLayoutEffect, useState, type ReactNode } from "react";
import { Button, Group, Modal, Stack, Text, type ButtonProps } from "@mantine/core";
import { useMayChange } from "../access";
import { useAction, type Run } from "../action";
import { Details } from "./Said";
import { Notice } from "./Notice";

// The dialog that asks first: what will happen, in full, and the action runs only on its own button (action.ts).
// While it runs the button shows it; if it fails the dialog stays open and says so: that nothing changed when the
// service refused it, that it may have gone through when no answer came back, and how much went through when only
// part of it did (PartlyDone, action.ts). ConfirmButton opens it from a button, and the command palette from a
// command whose button asks first (CommandPalette.tsx).
export function ConfirmDialog(props: {
  opened: boolean;
  onClose: () => void;
  // The dialog's title, as a question.
  title: string;
  // What will happen, and what will not.
  says: ReactNode;
  // The words on the button that goes ahead.
  confirm: string;
  // The dialog's way out, when "Not now" would read oddly beside the action's name.
  cancel?: string;
  color?: ButtonProps["color"];
  // The action, each send through `run`. A failure is shown in the dialog.
  onConfirm: (run: Run) => Promise<unknown> | unknown;
}) {
  const { opened, onClose, title, says, confirm, cancel, color, onConfirm } = props;
  const { busy, failed, act, clear } = useAction();
  // Asked again, it starts with no failure from the time before, and shows none even for a frame.
  useLayoutEffect(() => {
    if (opened) clear();
  }, [opened, clear]);
  async function go() {
    if (await act(onConfirm)) onClose();
  }
  return (
    <Modal opened={opened} onClose={() => !busy && onClose()} title={title} centered>
      <Stack gap="md">
        <Text size="sm" component="div">{says}</Text>
        {failed && (
          <Notice tone="error" title={failed.partly ? "Only part of it happened" : failed.answered ? "That did not happen" : "No answer came back"} data-testid="confirm-failed" action={{ none: "beside" }}>
            <Text size="sm">{failed.said}</Text>
            {failed.more && <Details>{failed.more}</Details>}
            <Text size="sm" mt={4}>
              {failed.answered ? "Nothing changed. Try again, or close this and fix what the message names." : failed.next}
            </Text>
          </Notice>
        )}
        <Group justify="flex-end">
          <Button variant="default" disabled={busy} onClick={onClose}>{cancel ?? "Not now"}</Button>
          <Button color={color} loading={busy} onClick={() => void go()}>{confirm}</Button>
        </Group>
      </Stack>
    </Modal>
  );
}

// A button that asks first (ConfirmDialog). For an action that cannot be taken back, or that stops or ships work.
// On a thing the viewer can only read (access.ts Holds), it is not drawn.
export function ConfirmButton(props: ButtonProps & {
  // The button's words, and the dialog's own button when `confirm` is not given.
  label: string;
  // The dialog's title, as a question.
  title: string;
  // What will happen, and what will not.
  says: ReactNode;
  confirm?: string;
  // The dialog's way out, when "Not now" would read oddly beside the action's name.
  cancel?: string;
  // The action, each send through `run`. A failure is shown in the dialog.
  onConfirm: (run: Run) => Promise<unknown> | unknown;
  "aria-label"?: string;
}) {
  const { label, title, says, confirm, cancel, onConfirm, ...button } = props;
  const [asking, setAsking] = useState(false);
  const drawn = useMayChange();
  if (!drawn) return null;
  return (
    <>
      <Button {...button} onClick={() => setAsking(true)}>{label}</Button>
      <ConfirmDialog opened={asking} onClose={() => setAsking(false)} title={title} says={says} confirm={confirm ?? label} cancel={cancel} color={button.color} onConfirm={onConfirm} />
    </>
  );
}
