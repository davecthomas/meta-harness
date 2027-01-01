import { useState, type SyntheticEvent } from "react";
import { TicketText } from "../../components/TicketText";
import { Anchor, Stack, Text } from "@mantine/core";
import type { IssueProgress } from "../../api";
import { IssueLink } from "../../components/ui";
import { refLabel } from "../../api";
import { opensPanel, useIssueOpens } from "./IssueOpens";

// The issues named, each a link to it in its tracker: "A", "A and B", "A, B and C".
// panel: a split issue the panel knows opens it, as its box does; any other is a link to its tracker.
function Named({ refs, panel = false }: { refs: string[]; panel?: boolean }) {
  const opener = useIssueOpens();
  // The button opens the panel, so its words are the issue's short name and no link to the tracker.
  const labels = new Map(refs.map((ref) => [ref, refLabel(ref)]));
  return (
    <>
      {refs.map((ref, n) => {
        const whole = panel && opener.of(ref);
        return (
        <span key={ref}>
          {n === 0 ? "" : n === refs.length - 1 ? " and " : ", "}
          {whole && opensPanel(whole) ? (
            <Anchor component="button" type="button" size="sm" onClick={() => opener.show(ref)}>{labels.get(ref)}</Anchor>
          ) : (
            <IssueLink issueRef={ref} />
          )}
        </span>
        );
      })}
    </>
  );
}

// What an issue was split into and why, and what it was split from. Nothing for an issue with neither.
// from: the issues it was split from (originals in splits.ts).
export function SplitNote({ issue, from = [] }: { issue: IssueProgress; from?: string[] }) {
  const [open, setOpen] = useState(false);
  const into = issue.split_into ?? [];
  // Split, with no record of what it became: its recorded reason is all there is to show.
  const only = !into.length && issue.was_split ? issue.held_reason : null;
  if (!into.length && !from.length && !only) return null;
  const why = into.length ? issue.split_why : null;
  // The card or row around it opens the issue's task, which a link or Why here must not. The note only stops their
  // clicks and keys, so it is no control itself.
  const stay = (e: SyntheticEvent) => e.stopPropagation();
  return (
    <Stack gap={2} role="presentation" onClick={stay} onKeyDown={stay} data-testid="split-note">
      {into.length > 0 && (
        <Text size="sm">
          {issue.split_for_size && "Too large for one task. "}Split into <Named refs={into} />
          {why && (
            <>
              {" · "}
              <Anchor component="button" type="button" size="sm" aria-expanded={open} onClick={() => setOpen(!open)}>Why</Anchor>
            </>
          )}
        </Text>
      )}
      {only && <Text size="sm"><TicketText>{only.charAt(0).toUpperCase() + only.slice(1)}</TicketText></Text>}
      {open && why && <Text size="sm"><TicketText>{why}</TicketText></Text>}
      {from.length > 0 && <Text size="sm">Split from <Named refs={from} panel /></Text>}
    </Stack>
  );
}
