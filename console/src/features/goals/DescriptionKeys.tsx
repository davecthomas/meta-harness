import { useRef, useState } from "react";
import { ActionIcon, Group, Loader, Stack, Text } from "@mantine/core";
import { IconX } from "@tabler/icons-react";
import { IssueLink } from "../../components/ui";
import type { IssueSource } from "../../api";
import { keysIn, keysInText, linksIn } from "./findIssues";
import { readKeys } from "./issueFinder";

// Issue keys pasted into a new goal's description name the goal's issues: they move into its Issues field,
// read and checked as a paste into Pick issues is. A key that can't be read stays in the description, and the
// field says why. Found with no model call, on a paste or on leaving the field, so typing is never interrupted.

export interface TakenKeys {
  // The keys read, to take out of the description.
  keys: string[];
  // The issues they name that the goal does not hold yet.
  refs: string[];
  // Whether the description was nothing but keys: the goal is then drafted from its issues.
  only: boolean;
}

export function useDescriptionKeys(props: { repos: string[]; source?: IssueSource; viaLabel: string[]; onTaken: (taken: TakenKeys) => void }) {
  const [why, setWhy] = useState<string[]>([]);
  // From the paste until the keys are taken. The store reads them (readKeys), and its own loading ends when the
  // answer lands, a moment before the keys move into the Issues field: the field would empty in between.
  const [reading, setReading] = useState(false);
  // The titles of the issues taken, for the Issues field to show.
  const [titles, setTitles] = useState<Record<string, string>>({});
  // Keys read already: leaving the field reads only new ones, and a paste reads them all again.
  const tried = useRef(new Set<string>());
  const pasted = useRef(false);
  const latest = useRef(props);
  latest.current = props;

  async function take(text: string, again: boolean) {
    const { repos, source } = latest.current;
    const keys = keysInText(text).filter((key) => again || !tried.current.has(key));
    if (!keys.length || !repos.length) return;
    keys.forEach((key) => tried.current.add(key));
    setReading(true);
    try {
      const read = await readKeys(keys, repos, source, undefined, linksIn(text));
      setWhy(read.why);
      setTitles((now) => ({ ...now, ...Object.fromEntries(read.taken.map(({ issue }) => [issue.ref, issue.title])) }));
      const held = new Set(latest.current.viaLabel);
      latest.current.onTaken({
        keys: read.taken.map(({ key }) => key),
        refs: read.taken.map(({ issue }) => issue.ref).filter((ref) => !held.has(ref)),
        only: keysIn(text).length > 0,
      });
    } finally {
      setReading(false);
    }
  }

  return {
    why,
    reading,
    titles,
    // The description field's own: a paste reads what it holds once the field has it.
    onPaste: () => {
      pasted.current = true;
    },
    onChange: (text: string) => {
      if (!pasted.current) return;
      pasted.current = false;
      void take(text, true);
    },
    onBlur: (text: string) => void take(text, false),
    // Another start for the goal: what was read for the last one goes.
    clear: () => {
      tried.current.clear();
      setWhy([]);
    },
  };
}

// The goal's Issues field beside its description, for a goal that is not made of issues that exist: the issues
// it holds, each with a button to take it out, and why a key in the description gave none.
export function DescriptionIssues(props: { refs: string[]; titles: Record<string, string>; why: string[]; reading: boolean; listed: boolean; onRemove: (ref: string) => void }) {
  const shown = props.listed ? props.refs : [];
  if (!shown.length && !props.why.length && !props.reading) return null;
  return (
    <Stack gap={4} data-testid="description-issues">
      {props.listed && (shown.length > 0 || props.reading) && (
        <Group gap="xs">
          <Text size="sm" fw={500}>Issues</Text>
          {props.reading && <Loader size="xs" aria-label="Reading the issues" />}
        </Group>
      )}
      {shown.map((ref) => (
        <Group key={ref} gap="xs" wrap="nowrap">
          <Text size="sm">
            {props.titles[ref] ?? ""} <IssueLink issueRef={ref} mono />
          </Text>
          <ActionIcon size="sm" variant="subtle" aria-label={`Take ${ref} out of the goal`} onClick={() => props.onRemove(ref)}>
            <IconX size={14} />
          </ActionIcon>
        </Group>
      ))}
      <div role="status">
        {props.why.map((why) => (
          <Text key={why} size="sm" c="orange">{why}</Text>
        ))}
      </div>
    </Stack>
  );
}
