import { useState } from "react";
import { Alert, Button, Group, Modal, Stack, Text } from "@mantine/core";
import { IconArrowBackUp } from "@tabler/icons-react";
import { api, refLabel, type IssueProgress } from "../../api";
import { errorText } from "../../components/ReadFailed";
import { IssueLink } from "../../components/ui";
import { reloadNeeds } from "../overview/needsYou";
import { goalChanged } from "./goalSync";
import { notMovedSend } from "../../action";

// Undo split on an open split issue's card, row or Graph line: the issue takes back its parts that are not done and
// runs as one task (planner/undo_split.py). Whether it is offered, and the confirm's sentence or why it waits, is
// the planner's to say (splits.undo_offer); this draws it.
export function UndoSplit({ goalId, issue, onChanged }: { goalId: string; issue: IssueProgress; onChanged: () => void }) {
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // What the tracker would not close, once the undo itself is done.
  const [left, setLeft] = useState<string[]>([]);
  const offer = issue.undo_split;
  if (!offer) return null;
  const name = refLabel(issue.ref);
  function dismiss() {
    setAsking(false);
    setError(null);
    if (left.length) {
      setLeft([]);
      onChanged();
    }
  }
  async function undo() {
    setBusy(true);
    setError(null);
    try {
      const answer = await notMovedSend(api.undoSplit(goalId, issue.ref));
      void reloadNeeds();
      goalChanged(goalId);
      if (answer.errors.length) setLeft(answer.errors);
      else {
        setAsking(false);
        onChanged();
      }
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  }
  // The card around it opens the issue, which a press here must not.
  return (
    <span role="presentation" onClick={(e) => e.stopPropagation()} onKeyDown={(e) => e.stopPropagation()} data-testid="undo-split">
      {offer.offered ? (
        <Button size="compact-xs" variant="default" leftSection={<IconArrowBackUp size={12} />} onClick={() => setAsking(true)} aria-label={`Undo the split of ${name}`}>
          Undo split
        </Button>
      ) : (
        <Text size="xs" c="dimmed">{offer.says}</Text>
      )}
      <Modal opened={asking} onClose={dismiss} title={`Undo the split of ${name}`}>
        <Stack gap="md" data-testid="undo-split-confirm">
          {left.length ? (
            <>
              <Text size="sm">The split is undone. The tracker left these open:</Text>
              <Stack gap={4}>{left.map((line) => <Text key={line} size="sm">{line}</Text>)}</Stack>
              <Group justify="flex-end"><Button variant="default" onClick={dismiss}>Close</Button></Group>
            </>
          ) : (
            <>
              <Text size="sm">{offer.says}</Text>
              <Text size="sm">
                The parts not done yet close in the tracker and leave the goal. Parts already done stay done, and <IssueLink issueRef={issue.ref} /> runs as one task that leaves their work as it is.
              </Text>
              {error && <Alert color="red" variant="light">{error}</Alert>}
              <Group justify="flex-end">
                <Button variant="default" onClick={dismiss}>Not now</Button>
                <Button loading={busy} onClick={() => void undo()}>Undo split</Button>
              </Group>
            </>
          )}
        </Stack>
      </Modal>
    </span>
  );
}

// Below the Graph, which draws no buttons in its boxes: each split issue that offers Undo split, or says why it waits.
export function UndoSplits({ goalId, issues, onChanged }: { goalId: string; issues: IssueProgress[]; onChanged: () => void }) {
  const offered = issues.filter((i) => i.undo_split);
  if (!offered.length) return null;
  return (
    <Stack gap="xs" mb="lg" data-testid="graph-undo-splits">
      {offered.map((i) => (
        <Group key={i.ref} gap="sm" wrap="nowrap">
          <Text size="sm" style={{ flex: 1 }}>{i.title || <IssueLink issueRef={i.ref} />}</Text>
          <UndoSplit goalId={goalId} issue={i} onChanged={onChanged} />
        </Group>
      ))}
    </Stack>
  );
}
