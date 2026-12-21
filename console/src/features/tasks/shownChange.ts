import { useState } from "react";
import { api, type Task } from "../../api";
import { useData } from "../../data";

// A change to Muxxy's own repo that a person approves, as the parts of its task's page read it
// (GET /v1/tasks/{id}/approval). An approval is for the commit its reader was shown, so each merge on the page names
// it, and nothing away from the page merges such a change.

// Whether a merge of the task's pull request is an approval, or is someone else's to give, by what its row serves.
export function approvedOnItsPage({ approval }: Pick<Task, "approval">): boolean {
  return !!approval && (approval.waits || approval.sent_back || !!approval.needs || !approval.merges);
}

// The change as Muxxy reads it now, or nothing with no task. It is read again on a pace while its checks run, and
// while GitHub has not answered.
export function useShownChange(taskId: string | null) {
  const [going, setGoing] = useState(false);
  const shown = useData(taskId ? api.taskApproval(taskId, going) : null);
  const { data } = shown;
  const again = data?.checks?.state === "pending" || data?.read_now === false;
  if (data && again !== going) setGoing(again);
  return shown;
}

// The commit a merge from the Task Manager's panel or the top of the page names. undefined: the merge approves
// nothing, so it names none. null: it is an approval, and Muxxy has shown its reader no commit yet, so no merge is
// offered.
export function useShownCommit(task: Task): string | null | undefined {
  const approves = !!task.approval?.needs && task.approval.merges;
  const { data } = useShownChange(approves ? task.id : null);
  return approves ? data?.head_sha || null : undefined;
}
