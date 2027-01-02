import { IssueLink } from "../../components/ui";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Button, Checkbox, Group, List, Loader, Modal, Paper, Stack, Text } from "@mantine/core";
import { api, type IssueProgress } from "../../api";
import { ReadFailed } from "../../components/ReadFailed";
import { Failed, ISSUE_TRACKERS } from "../../components/Failed";
import { Said } from "../../components/Said";
import { fresh, useData } from "../../data";
import { useAction } from "../../action";
import { Notice } from "../../components/Notice";
import { changeLink } from "./changeLink";

// The goal's issues that stay where they are because they are not in the status their project needs. The
// planner decides which those are (planner/ready.py).
export const notReady = (issues: IssueProgress[]): IssueProgress[] => issues.filter((i) => i.waits_for_status);
// Of those, the ones Include can move: an issue whose project has no pick-up status waits for a sysadmin to choose one.
const choosable = (issues: IssueProgress[]): IssueProgress[] => notReady(issues).filter((i) => !i.pickup_unset);

function Issue({ issue }: { issue: IssueProgress }) {
  return (
    <>
      {issue.title ? `${issue.title} ` : ""}
      <IssueLink issueRef={issue.ref} mono />{" "}
      <Text span size="xs" c="dimmed">{issue.tracker_status}</Text>
    </>
  );
}

// The dialog: only the issues that are not ready, each with a checkbox. A checked one is moved to the status its
// project needs and included, and the rest are left out. It reads them when it opens, so it never offers one that
// became ready since: a tracker sends no event when an issue's status changes, and the page may hold a copy read
// before that.
function ChooseDialog({ goalId, onClose, onDone }: { goalId: string; onClose: () => void; onDone: () => void }) {
  const read = useData(api.goalIssuesChecked(goalId));
  // How the read begun as the dialog opened ended. Until it lands, the list is not offered. After it fails, the
  // list is offered once the store's next read lands.
  const [opening, setOpening] = useState<"reading" | "landed" | "failed">("reading");
  useEffect(() => {
    let shown = true;
    fresh(api.goalIssuesChecked(goalId)).then(
      () => shown && setOpening("landed"),
      () => shown && setOpening("failed"),
    );
    return () => {
      shown = false;
    };
  }, [goalId]);
  const current = opening === "landed" || (opening === "failed" && read.error === null);
  const issues: IssueProgress[] | null = current && read.data ? choosable(read.data.issues) : null;
  const readFailed = opening === "failed" && !issues ? read.error : null;
  // A failed save is said above the dialog's buttons, with what to do next (action.ts).
  const { busy: saving, failed, act } = useAction();
  // The choice was saved, and left the goal nothing to plan, so it did not start.
  const [unplanned, setUnplanned] = useState(false);
  // The included issues the tracker did not move, each with its reason: they still wait.
  const [notMoved, setNotMoved] = useState<{ ref: string; reason: string }[]>([]);
  const [included, setIncluded] = useState<string[]>([]);

  const save = () =>
    act(async (run) => {
      setUnplanned(false);
      setNotMoved([]);
      // The store reads the goal, its issues and the needs again before the button lets go.
      const answer = await run(api.chooseStatuses(goalId, included, issues!.map((i) => i.ref).filter((ref) => !included.includes(ref))));
      onDone();
      const stuck = answer.not_moved ?? [];
      setNotMoved(stuck);
      setIncluded([]);
      if (!answer.planned) setUnplanned(true);
      else if (!stuck.length) onClose();
    });

  const needs = [...new Set((issues ?? []).map((i) => i.awaits_status))].join(" or ");
  return (
    <Modal opened onClose={onClose} title="Issues that aren't ready" size="lg">
      <Stack gap="md">
        {readFailed && <ReadFailed what="the goal's issues" error={readFailed} more={read.more} />}
        {!issues && !readFailed && <Loader aria-label="Loading the issues" />}
        {issues?.length === 0 && <Text size="sm">Every issue is ready now.</Text>}
        {issues && issues.length > 0 && (
          <>
            <Text size="sm">These aren't in {needs}. Check the ones to move there and include.</Text>
            <Checkbox.Group aria-label="Issues to include" value={included} onChange={setIncluded}>
              <Stack gap="xs">
                {issues.map((issue) => <Checkbox key={issue.ref} value={issue.ref} label={<Issue issue={issue} />} />)}
              </Stack>
            </Checkbox.Group>
          </>
        )}
        {notMoved.length > 0 && (
          <Notice tone="error" role="alert" data-testid="not-moved" action={{ none: "beside" }}>
            <Text size="sm">These didn't move, so they still wait:</Text>
            <List size="sm" spacing={2}>
              {notMoved.map((item) => (
                <List.Item key={item.ref}>
                  <IssueLink issueRef={item.ref} mono /> <Said raw={item.reason} inline />
                </List.Item>
              ))}
            </List>
          </Notice>
        )}
        {unplanned && (
          <Notice tone="warning" action={<Button size="xs" variant="default" component={Link} to={changeLink(goalId, 3)}>Add issues</Button>}>
            Your choice is saved. The goal has no issues left to plan, so it hasn't started. Add issues to it, then start it.
          </Notice>
        )}
        {failed && <Failed failure={failed} />}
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

// On the goal's page: its issues that are not ready, off the board, so they can be included at any time. Those
// whose project has no pick-up status wait for a sysadmin to choose one in Issue trackers.
export function NotReadyIssues({ goalId, issues, readOnly, onChanged }: { goalId: string; issues: IssueProgress[]; readOnly: boolean; onChanged: () => void }) {
  const waiting = notReady(issues);
  if (!waiting.length) return null;
  const unset = waiting.some((issue) => issue.pickup_unset);
  return (
    <Paper withBorder p="md" radius="md" mb="md" data-testid="not-ready">
      <Group justify="space-between" mb="xs">
        <Text fw={600}>Issues that aren't ready ({waiting.length})</Text>
        <Group gap="xs">
          {unset && <Button size="xs" variant="default" component={Link} to={ISSUE_TRACKERS.to}>{ISSUE_TRACKERS.label}</Button>}
          {!readOnly && choosable(issues).length > 0 && <ChooseIssues goalId={goalId} onDone={onChanged} />}
        </Group>
      </Group>
      {unset && <Text size="sm" mb="xs">This goal's project has no pick-up status, so Muxxy picks up none of its issues. A sysadmin chooses one in Issue trackers.</Text>}
      <List size="sm" spacing={2}>{waiting.map((issue) => <List.Item key={issue.ref}><Issue issue={issue} /></List.Item>)}</List>
    </Paper>
  );
}
