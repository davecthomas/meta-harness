import { Alert, Anchor, List, Stack, Text } from "@mantine/core";
import { IconAlertTriangle } from "@tabler/icons-react";
import { Link } from "react-router-dom";
import type { MhEvent, Task } from "../../api";
import { useAdmin } from "../../components/Role";
import { moneyText } from "../../money";

export const TITLES: Record<string, string> = {
  failed: "This task failed",
  review_unresolved: "The review loop ended without a clean review",
};

// A run that ended without finishing, from its attempt_finished event.
function unfinished(events: MhEvent[]): MhEvent[] {
  return events.filter((e) => e.event_type === "attempt_finished" && e.payload.status !== "FINISHED");
}

// A failed or unresolved task says so at the top of its page: why it ended, each run that did not finish, and
// where its log lines are. Nothing for a task in any other status.
export function TaskFailure({ task, status, events }: { task: Task; status: string; events: MhEvent[]; onChanged?: () => void }) {
  const admin = useAdmin();
  const title = TITLES[status];
  if (!title) return null;
  const runs = unfinished(events);
  // What went wrong, as the server says it (supervisor/explain.py), with the supervisor's own finding that a
  // clean review was kept from merging by a conflict. The ways out are the Task Manager's moves, drawn once in its
  // panel, which this sits in.
  const diagnosis = task.standing?.diagnosis ?? null;
  const heading = diagnosis?.kind === "clean_conflict" ? "The review passed, but a conflict blocks the merge" : title;
  return (
    <Alert color={status === "failed" ? "red" : "orange"} title={heading} icon={<IconAlertTriangle size={18} />} role="alert">
      <Stack gap="xs">
        {diagnosis && (
          <>
            <Text size="sm" fw={600}>{diagnosis.summary}</Text>
            <Text size="sm">{diagnosis.cause}</Text>
            {!task.standing?.recommended && <Text size="sm"><Text span fw={600}>What to do:</Text> {diagnosis.fix}</Text>}
            {diagnosis.detail && <Text size="xs" c="dimmed" ff="monospace" style={{ wordBreak: "break-word" }}>{moneyText(diagnosis.detail)}</Text>}
          </>
        )}
        {runs.length > 0 && (
          <List size="sm" spacing={2}>
            {runs.map((e) => (
              <List.Item key={e.position}>
                <Anchor component={Link} to={`/tasks/${task.id}?run=${encodeURIComponent(e.run_id ?? "")}`} size="sm">
                  Run {e.payload.attempt}
                </Anchor>{" "}
                ({e.payload.tier}) on {e.payload.candidate}: {e.payload.detail}
              </List.Item>
            ))}
          </List>
        )}
        {admin ? (
          <Anchor component={Link} to={`/sysadmin/logs?q=${encodeURIComponent(task.id)}&minutes=1440`} size="sm">
            Warnings and errors logged for this task
          </Anchor>
        ) : (
          <Text size="sm" c="dimmed">An admin can read the warnings and errors logged for this task, on the Logs page.</Text>
        )}
      </Stack>
    </Alert>
  );
}
