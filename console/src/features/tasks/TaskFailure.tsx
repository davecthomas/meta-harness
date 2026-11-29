import { Alert, Anchor, List, Stack, Text } from "@mantine/core";
import { IconAlertTriangle } from "@tabler/icons-react";
import { Link } from "react-router-dom";
import type { MhEvent, Task } from "../../api";
import { useAdmin } from "../../components/Role";
import { cleanButConflicting, diagnose } from "./diagnosis";
import { Remedies } from "./Remedies";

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
export function TaskFailure({ task, status, events, onChanged }: { task: Task; status: string; events: MhEvent[]; onChanged?: () => void }) {
  const admin = useAdmin();
  const title = TITLES[status];
  if (!title) return null;
  const runs = unfinished(events);
  // The Task Manager's panel, which this sits in, offers the moves when the supervisor ranked any: the ways
  // out are then said once, there.
  const offered = task.standing?.owner === "operator" && (task.standing.moves ?? []).length > 0;
  const found = diagnose({ status, reason: task.status_reason });
  // The last review's verdict, from the task's events: clean means the review passed and something after it,
  // a conflict with the base, kept the pull request from merging.
  const lastReview = [...events].reverse().find((e) => e.event_type === "pull_request_reviewed");
  const diagnosis = found && status === "review_unresolved" && found.kind === "fix_rounds" && lastReview?.payload.verdict === "clean" ? cleanButConflicting(found) : found;
  const heading = diagnosis?.kind === "clean_conflict" ? "The review is clean, and the merge waits on a conflict" : title;
  return (
    <Alert color={status === "failed" ? "red" : "orange"} title={heading} icon={<IconAlertTriangle size={18} />} role="alert">
      <Stack gap="xs">
        {diagnosis && (
          <>
            <Text size="sm" fw={600}>{diagnosis.summary}</Text>
            <Text size="sm">{diagnosis.cause}</Text>
            {!offered && <Text size="sm"><Text span fw={600}>What to do:</Text> {diagnosis.fix}</Text>}
            {!offered && <Remedies diagnosis={{ ...diagnosis, remedies: diagnosis.remedies.filter((r) => r !== "task") }} tasks={[task]} issueRef={task.external_ref} steps={{ status, complexity: task.complexity, pr_url: task.pr_url }} onChanged={onChanged} />}
            {diagnosis.detail && <Text size="xs" c="dimmed" ff="monospace" style={{ wordBreak: "break-word" }}>{diagnosis.detail}</Text>}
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
