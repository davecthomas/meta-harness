import { Alert, Text } from "@mantine/core";
import { IconAlertTriangle } from "@tabler/icons-react";
import type { IssueProgress, Task } from "../../api";
import { replaced } from "./splits";
import { NO_NEEDS, type NeedOf } from "./GoalBoard";
import { FAILED_NEEDS, FailureGroups, groupFailures, type FailureGroup } from "../tasks/FailureGroups";

const FAILED = ["failed", "review_unresolved"];

// What an ended goal left unfinished: its issues whose task failed, ended unresolved or was held for budget, or
// that the planner refused. Said as history, with no button. Not one the goal set aside, nor one whose parts
// ran in its place.
export function leftUnfinished(issues: IssueProgress[]): IssueProgress[] {
  return issues.filter((i) => !i.set_aside && !replaced(i)).filter((i) => i.refused_reason || i.task_waiting_on || (i.task_status !== null && FAILED.includes(i.task_status)));
}

// The goal's issues the list of needs asks about (GET /v1/needs, through needsYou.ts). Which issues need the
// operator is the list's to say: this page counts and draws them, so its count is the Overview's and the inbox's.
export function asked(issues: IssueProgress[], need: NeedOf): IssueProgress[] {
  return issues.filter((i) => need(i));
}

// The asked-about issues by what went wrong: those that failed the same way are one group. One with nothing
// wrong (a pull request ready to merge) is in no group; its card has its button.
export function groups(issues: IssueProgress[], tasks: Record<string, Task> = {}, need: NeedOf = NO_NEEDS): FailureGroup[] {
  return groupFailures(
    issues.map((i) => ({
      key: i.ref,
      name: (i.task_id && tasks[i.task_id]?.title) || i.title || i.ref.replace(/^[a-z]+:/, ""),
      taskId: i.task_id,
      issueRef: i.ref,
      status: i.task_status,
      reason: i.task_status_reason,
      waitingOn: i.task_waiting_on,
      refused: i.refused_reason,
      retry: FAILED_NEEDS.includes(need(i)?.action ?? ""),
      max_usd: i.task_id ? tasks[i.task_id]?.max_usd : undefined,
    })),
  );
}

// A goal with issues that need the operator says so above its board: how many, as the list of needs counts
// them, and for the ones that failed, what went wrong, why, and what to do, once for those that failed the
// same way. Nothing when the list asks about none.
// ended: the goal is met or canceled. Its failed work is then said as what was left, with no button: an ended
// goal asks nothing of anyone, and a retry would start work the goal no longer wants.
export function GoalFailures({ issues, tasks, need = NO_NEEDS, onChanged, ended = false }: { issues: IssueProgress[]; tasks: Record<string, Task>; need?: NeedOf; onChanged?: () => void; ended?: boolean }) {
  if (ended) {
    const total = leftUnfinished(issues).length;
    if (!total) return null;
    return (
      <Alert color="gray" variant="light" title={`${total} ${total === 1 ? "issue was" : "issues were"} left unfinished when the goal ended`} mb="md" data-testid="goal-left-unfinished">
        Nothing here needs you. To work on {total === 1 ? "it" : "them"} again, reopen the goal. Then you can retry each one from here.
      </Alert>
    );
  }
  const yours = asked(issues, need);
  const total = yours.length;
  if (!total) return null;
  const found = groups(yours, tasks, need);
  const rest = total - found.reduce((n, g) => n + g.items.length, 0);
  const count = `${total} ${total === 1 ? "issue needs" : "issues need"} you`;
  return (
    <Alert color="red" title={count} icon={<IconAlertTriangle size={18} />} mb="md" role="alert" data-testid="goal-failures">
      <FailureGroups groups={found} onChanged={onChanged} />
      {rest > 0 && <Text size="sm" mt={found.length ? "sm" : 0} data-testid="goal-failures-rest">{found.length ? `${rest} more ${rest === 1 ? "is" : "are"}` : total === 1 ? "It is" : "They are"} on the Board under Needs attention, each with its button.</Text>}
    </Alert>
  );
}
