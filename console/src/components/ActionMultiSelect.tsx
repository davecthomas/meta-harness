// Created by the meta-harness in run t-39e677008687:run-10 on harness:pi-lean/claude:claude-opus-5-5.

import { useEffect, useState } from "react";
import { MultiSelect, Text, type MultiSelectProps } from "@mantine/core";
import { useMayChange } from "../access";
import { useAction, type Run } from "../action";
import { Failed } from "./Failed";

// How long "Saved" shows after a change.
const SAVED_MS = 2500;

// A multi-select whose every change is sent at once. From the change until the page shows the result the field
// takes no other change and the line under it says "Saving…" (action.ts); then "Saved" for a moment, since
// nothing else may show the change went through. A failure shows under it with what to do next. On a thing the
// viewer can only read (access.ts Holds), it shows its values and takes no change.
export function ActionMultiSelect(props: Omit<MultiSelectProps, "onChange"> & {
  // Sends the picked values, each send through `run`.
  onCommit: (value: string[], run: Run) => Promise<unknown> | unknown;
  // What the line under the field says when nothing is being saved.
  hint: string;
}) {
  const { onCommit, hint, disabled, ...field } = props;
  const action = useAction();
  const changes = useMayChange();
  const [saved, setSaved] = useState(false);
  useEffect(() => {
    if (!saved) return;
    const timer = setTimeout(() => setSaved(false), SAVED_MS);
    return () => clearTimeout(timer);
  }, [saved]);
  const save = async (value: string[]) => {
    setSaved(false);
    if (await action.act((run) => onCommit(value, run))) setSaved(true);
  };
  return (
    <>
      <MultiSelect {...field} onChange={(value) => void save(value)} disabled={disabled || action.busy} readOnly={field.readOnly || !changes} aria-busy={action.busy || undefined} />
      <Text size="xs" c={saved ? "teal" : "dimmed"} fw={saved ? 500 : 400} data-testid="action-saved" aria-live="polite">
        {action.busy ? "Saving…" : saved ? "Saved" : hint}
      </Text>
      {action.failed && <Failed failure={action.failed} />}
    </>
  );
}
