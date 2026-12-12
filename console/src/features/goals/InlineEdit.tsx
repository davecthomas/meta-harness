import { errorText } from "../../components/ReadFailed";
import type { ReactNode } from "react";
import { Text } from "@mantine/core";
import { InlineField, type DraftProps } from "../../components/InlineField";

export type { DraftProps };

// A commit for InlineField from a save that throws when refused: the refusal's words become the reason under the
// input. A validation error's list of fields is already words by then (client.ts, `call`).
function saved<T>(save: (value: T) => Promise<unknown>) {
  return async (value: T): Promise<string | undefined> => {
    try {
      await save(value);
      return undefined;
    } catch (err) {
      return errorText(err);
    }
  };
}

// A goal's field that saves to the API as soon as it is committed. It is the console's one click-to-edit
// field (components/InlineField) with the goal's own input and a save that may be refused; how it opens,
// commits, cancels and shows a refusal is that component's.
export function InlineEdit<T>(props: {
  // What the field is, for its accessible name ("Edit budget").
  label: string;
  value: T;
  display: ReactNode;
  readOnly?: boolean;
  multiline?: boolean;
  // In the page heading: the value names the heading, so the field takes no button role or name of its own.
  heading?: boolean;
  same?: (a: T, b: T) => boolean;
  // Why the draft cannot be saved, checked before it is sent; null when it can.
  check?: (draft: T) => string | null;
  save: (draft: T) => Promise<unknown>;
  input: (draft: DraftProps<T>) => ReactNode;
}) {
  return (
    <InlineField
      kind="custom"
      label={props.label}
      value={props.value}
      display={props.display}
      readOnly={props.readOnly}
      multiline={props.multiline}
      heading={props.heading}
      same={props.same ?? Object.is}
      check={props.check}
      input={props.input}
      onCommit={saved(props.save)}
    />
  );
}

// A switch that saves when flipped, says it is saving, and shows a refusal under it. Read-only, its value in words.
export function InlineSwitch(props: {
  label: string;
  checked: boolean;
  onText: string;
  offText: string;
  readOnly?: boolean;
  save: (checked: boolean) => Promise<unknown>;
}) {
  const text = props.checked ? props.onText : props.offText;
  if (props.readOnly) return <Text size="sm">{text}</Text>;
  return <InlineField kind="switch" label={props.label} nameByLabel switchLabel={text} value={props.checked} onCommit={saved(props.save)} />;
}
