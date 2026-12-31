import { Text } from "@mantine/core";
import { IconAlertTriangle } from "@tabler/icons-react";
import type { IssueProgress, Task } from "../../api";
import { asked, hasCard, NO_NEEDS, type NeedOf } from "./GoalBoard";
import { FAILED_NEEDS, FailureGroups, groupFailures, type FailureGroup } from "../tasks/FailureGroups";
import { Notice } from "../../components/Notice";

const FAILED = ["failed", "review_unresolved"];

// What an ended goal left unfinished: its issues whose task failed, ended unresolved or was held for budget, or
// that the planner refused. Said as history, with no button. Not one the goal set aside, nor one with no card
// (hasCard): a split issue whose parts ran in its place.
export function leftUnfinished(issues: IssueProgress[]): IssueProgress[] {
  return issues.filter((i) => !i.set_aside && hasCard(i)).filter((i) => i.refused_reason || (i.task_waiting_on && i.task_waiting_on !== "sandbox") || (i.task_status !== null && FAILED.includes(i.task_status)));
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
      diagnosis: i.diagnosis,
      retry: FAILED_NEEDS.includes(need(i)?.action ?? ""),
      task: i.task_id ? tasks[i.task_id] : null,
    })),
  );
}

// A goal with issues that need the operator says so above its board: how many, as the list of needs (GET
// /v1/needs, through needsYou.ts) asks about them and the Board draws them (asked), and for the ones that failed,
// what went wrong, why, and what to do, once for those that failed the same way. Nothing when the list asks about
// none.
// ended: the goal is met or canceled. Its failed work is then said as what was left, with no button: an ended
// goal asks nothing of anyone, and a retry would start work the goal no longer wants.
export function GoalFailures({ issues, tasks, need = NO_NEEDS, onChanged, ended = false }: { issues: IssueProgress[]; tasks: Record<string, Task>; need?: NeedOf; onChanged?: () => void; ended?: boolean }) {
  if (ended) {
    const total = leftUnfinished(issues).length;
    if (!total) return null;
    return (
      <Notice tone="quiet" title={`${total} ${total === 1 ? "issue was" : "issues were"} left unfinished when the goal ended`} mb="md" data-testid="goal-left-unfinished">
        Nothing here needs you. To work on {total === 1 ? "it" : "them"} again, reopen the goal. Then you can retry each one from here.
      </Notice>
    );
  }
  const yours = asked(issues, need);
  const total = yours.length;
  if (!total) return null;
  const found = groups(yours, tasks, need);
  const rest = total - found.reduce((n, g) => n + g.items.length, 0);
  const count = `${total} ${total === 1 ? "issue needs" : "issues need"} you`;
  return (
    <Notice tone="error" title={count} icon={<IconAlertTriangle size={18} />} mb="md" role="alert" data-testid="goal-failures">
      <FailureGroups groups={found} onChanged={onChanged} />
      {rest > 0 && <Text size="sm" mt={found.length ? "sm" : 0} data-testid="goal-failures-rest">{found.length ? `${rest} more ${rest === 1 ? "is" : "are"}` : total === 1 ? "It is" : "They are"} on the Board under Needs attention, each with its button.</Text>}
    </Notice>
  );
}
