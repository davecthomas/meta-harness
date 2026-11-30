import { useEffect, useState } from "react";
import { Alert, Anchor, Button, Checkbox, Group, List, Loader, Modal, Paper, Stack, Text } from "@mantine/core";
import { api, issueUrl, refLabel, type IssueProgress } from "../../api";
import { errorText, ReadFailed } from "../../components/ReadFailed";
import { reloadNeeds } from "../overview/needsYou";
import { goalChanged } from "./goalSync";

// The goal's issues that stay where they are because they are not in the status their project needs. The
// planner decides which those are (planner/ready.py).
export const notReady = (issues: IssueProgress[]): IssueProgress[] => issues.filter((i) => i.waits_for_status);

function Issue({ issue }: { issue: IssueProgress }) {
  const url = issueUrl(issue.ref);
  return (
    <>
      {issue.title || refLabel(issue.ref)}{" "}
      {url ? <Anchor href={url} target="_blank" rel="noreferrer" size="xs" ff="monospace">{refLabel(issue.ref)}</Anchor> : <Text span size="xs" ff="monospace">{refLabel(issue.ref)}</Text>}{" "}
      <Text span size="xs" c="dimmed">{issue.tracker_status}</Text>
    </>
  );
}

// The dialog: only the issues that are not ready, each with a checkbox. A checked one is included, and the rest
// are left out. It reads them when it opens, so it never offers one that became ready since.
function ChooseDialog({ goalId, onClose, onDone }: { goalId: string; onClose: () => void; onDone: () => void }) {
  const [issues, setIssues] = useState<IssueProgress[] | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [included, setIncluded] = useState<string[]>([]);
  useEffect(() => {
    api.goalIssues(goalId).then((found) => setIssues(notReady(found)), (err) => setFailed(errorText(err)));
  }, [goalId]);

  async function save() {
    setSaving(true);
    try {
      const answer = await api.chooseStatuses(goalId, included, issues!.map((i) => i.ref).filter((ref) => !included.includes(ref)));
      void reloadNeeds();
      goalChanged(goalId);
      onDone();
      if (answer.planned) onClose();
      else setError("Your choice is saved. The goal has no issues left to plan, so it hasn't started. Add issues to it, then start it.");
    } catch (err) {
      setError(errorText(err));
    } finally {
      setSaving(false);
    }
  }

  const needs = [...new Set((issues ?? []).map((i) => i.awaits_status))].join(" or ");
  return (
    <Modal opened onClose={onClose} title="Issues that aren't ready" size="lg">
      <Stack gap="md">
        {failed && <ReadFailed what="the goal's issues" error={failed} />}
        {!issues && !failed && <Loader aria-label="Loading the issues" />}
        {issues?.length === 0 && <Text size="sm">Every issue is ready now.</Text>}
        {issues && issues.length > 0 && (
          <>
            <Text size="sm">These aren't in {needs}. Check the ones to include anyway.</Text>
            <Checkbox.Group aria-label="Issues to include anyway" value={included} onChange={setIncluded}>
              <Stack gap="xs">
                {issues.map((issue) => <Checkbox key={issue.ref} value={issue.ref} label={<Issue issue={issue} />} />)}
              </Stack>
            </Checkbox.Group>
          </>
        )}
        {error && <Alert color="red" variant="light">{error}</Alert>}
        <Group justify="flex-end">
          <Button variant="default" onClick={onClose}>Close</Button>
          {issues && issues.length > 0 && (
            <Button loading={saving} onClick={() => void save()}>
              {included.length ? `Include ${included.length} of ${issues.length}` : issues.length === 1 ? "Leave it out" : `Leave out all ${issues.length}`}
            </Button>
          )}
        </Group>
      </Stack>
    </Modal>
  );
}

// The button that opens it, wherever the question is asked.
export function ChooseIssues({ goalId, onDone }: { goalId: string; onDone: () => void }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button size="xs" variant="default" onClick={() => setOpen(true)}>Choose issues</Button>
      {open && <ChooseDialog goalId={goalId} onClose={() => setOpen(false)} onDone={onDone} />}
    </>
  );
}

// On the goal's page: its issues that are not ready, off the board, so they can be included at any time.
export function NotReadyIssues({ goalId, issues, readOnly, onChanged }: { goalId: string; issues: IssueProgress[]; readOnly: boolean; onChanged: () => void }) {
  const waiting = notReady(issues);
  if (!waiting.length) return null;
  return (
    <Paper withBorder p="md" radius="md" mb="md" data-testid="not-ready">
      <Group justify="space-between" mb="xs">
        <Text fw={600}>Issues that aren't ready ({waiting.length})</Text>
        {!readOnly && <ChooseIssues goalId={goalId} onDone={onChanged} />}
      </Group>
      <List size="sm" spacing={2}>{waiting.map((issue) => <List.Item key={issue.ref}><Issue issue={issue} /></List.Item>)}</List>
    </Paper>
  );
}
