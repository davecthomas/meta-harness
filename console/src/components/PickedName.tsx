import { Autocomplete, Text } from "@mantine/core";
import type { Run } from "../action";
import { InlineField, type CommitResult } from "./InlineField";

// The list's own spelling of a name, whatever capitals it was typed in; undefined when the list has none.
function onList(known: string[] | null, name: string): string | undefined {
  return (known ?? []).find((k) => k.toLowerCase() === name.trim().toLowerCase());
}

export type PickedNameProps = {
  // What the operator sees and the field's accessible name.
  label: string;
  // The kind of name, such as "status", and whose list it is, such as the project.
  what: string;
  where: string;
  value: string;
  // How the value reads when it is not being edited, and how a name reads in the list to pick from. Left out: as the
  // name itself. A name's own spelling is taken as well as the words the list shows for it, and so are words that end
  // in "(<name>)", which the field may hold from before its words changed.
  shown?: string;
  said?: (name: string) => string;
  // Shown when there is no value.
  empty: string;
  // What an empty field means, said beside a refused name. Left out: the default applies.
  emptied?: string;
  // The service's list: null while it loads.
  known: string[] | null;
  // Why the list cannot be read, else null.
  unreadable: string | null;
  testId: string;
  changed?: boolean;
  readOnly?: boolean;
  // Reasons about the value from elsewhere, such as a refused save, shown under it.
  reasons?: string[];
  // Opens the field when it is first shown, as a link to the setting asks.
  opened?: boolean;
  // A list that was read refuses every name it lacks, even when it is empty. Without strict an empty list
  // takes any name.
  strict?: boolean;
  // Takes the name, "" when it was emptied. One that saves it runs its send through `run`.
  onCommit: (name: string, run: Run) => CommitResult | Promise<CommitResult>;
};

// A name that must match something a service can list, such as a status or an issue type: picked from that
// list, so it is not mistyped. A name the list lacks is refused, and one already saved is marked. When the
// list cannot be read (unreadable: why), or is empty and the field is not strict, the name can still be typed.
export function PickedName(props: PickedNameProps) {
  const { known, said = (name: string) => name } = props;
  // The name a draft stands for: one on the list by its words or its spelling, else what was typed.
  const named = (draft: string) => {
    const typed = draft.trim();
    const ending = props.said && /\(([^()]+)\)$/.exec(typed)?.[1];
    return (known ?? []).find((name) => said(name) === typed) ?? onList(known, typed) ?? (ending ? onList(known, ending) : undefined) ?? typed;
  };
  const listed = !!known?.length || (!!props.strict && known !== null && !props.unreadable);
  return (
    <div>
      <InlineField
        kind="custom"
        label={props.label}
        value={onList(known, props.value) ? said(props.value) : props.value}
        display={props.value ? <Text size="sm">{props.shown ?? props.value}</Text> : <Text size="sm" c="dimmed">{props.empty}</Text>}
        changed={props.changed}
        readOnly={props.readOnly}
        reasons={props.reasons}
        opened={props.opened}
        same={props.said && ((a: string, b: string) => named(a) === named(b))}
        check={(draft: string) =>
          listed && draft.trim() && !onList(known, named(draft)) ? `${props.where} has no ${props.what} named ${draft.trim()}: pick one from the list, or leave it empty${props.emptied ?? " for the default"}` : null
        }
        input={(draft) => (
          <Autocomplete
            aria-label={props.label}
            size="xs"
            w={props.said ? 320 : 220}
            maw="100%"
            placeholder={known === null && !props.unreadable ? "Loading…" : known?.length ? `Pick ${/^[aeiou]/i.test(props.what) ? "an" : "a"} ${props.what}` : listed ? `No ${props.what} to pick` : "Type its name"}
            value={draft.value}
            onChange={draft.onChange}
            data={(known ?? []).map(said)}
            error={draft.invalid}
            maxDropdownHeight={260}
          />
        )}
        onCommit={(v: string, run) => props.onCommit(named(v), run)}
      />
      {listed && props.value && !onList(known, props.value) ? (
        <Text size="xs" c="orange" data-testid={props.testId}>{props.where} has no {props.what} named {props.value}</Text>
      ) : null}
    </div>
  );
}

// Says why a list could not be read, and that each name must then be typed exactly.
export function Unreadable({ what, error }: { what: string; error: string | null }) {
  return error ? <Text size="xs" c="orange">The {what} could not be listed, so type each exactly: {error}</Text> : null;
}
