import { Text } from "@mantine/core";
import { IconGitMerge } from "@tabler/icons-react";
import type { Task } from "../../api";
import { CommandButton } from "../../components/CommandButton";
import { MERGES, offeredMoves } from "./TaskManagerPanel";
import { useShownCommit } from "./shownChange";
import { MERGE_SAYS, TASK } from "./taskCommands";

// What each action does, said on the button's tooltip and in its dialog, so none has to be guessed.
export function describe(action: "retry" | "merge" | "cancel" | "done", task: Task): string {
  if (action === "retry")
    return task.pr_url
      ? "Sends the task back to the queue. Its pull request goes through checks, review and fixes again. Its fix rounds and its spend start again from zero. If the pull request has merged, the task closes."
      : "Sends the task back to the queue. If a problem outside the task stopped it, the next run goes on from the last run's work. Otherwise it runs from the start. Its spend starts again from zero.";
  if (action === "merge") return MERGE_SAYS;
  if (action === "done") return "Marks the task closed, because its pull request merged. Nothing changes on GitHub.";
  return "Marks the task canceled. Its pull request stays open on GitHub; close it there if you don't want it.";
}

// The served retry rule's line while the retry is coming. The store reads the task when its 2 minutes end (api.ts
// `task`): with no retry, the task is then served as the person's (moves.has_it), so the Task Manager's panel says the
// reason beside the Retry it serves, and this line goes.
const retrySays = (task: Task): string => (task.retry?.coming ? task.retry.says : "");

// Merge, saying what it does, when the task's served moves offer one that merges (MERGES), so never for a step Muxxy
// takes itself: the task's command (taskCommands.ts). Retry is
// the Task Manager's move, drawn once in its panel. A merged task's end is Muxxy's to record (the supervisor's
// pull_request_ended), so none offers Mark done. The merge's answer is the task, which every page shows at once
// (action.ts).
export function TaskActions({ task, merged }: {
  task: Task;
  // Whether the task's pull request merged, as its events record.
  merged: boolean;
}) {
  const says = retrySays(task);
  const commit = useShownCommit(task);
  const offered = offeredMoves(task);
  const canMerge = offered.some((move) => MERGES.includes(move)) && !merged && commit !== null;
  return (
    <>
      {says && <Text size="sm" c="dimmed">{says}</Text>}
      {canMerge && <CommandButton command={TASK.merge} given={{ task: task.id, commit }} color="teal" variant="light" leftSection={<IconGitMerge size={16} />} />}
    </>
  );
}
