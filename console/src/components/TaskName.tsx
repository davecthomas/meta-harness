import { ActionIcon, Anchor, CopyButton, Tooltip } from "@mantine/core";
import { IconCheck, IconCopy } from "@tabler/icons-react";
import { Link } from "react-router-dom";
import { api, type Task } from "../api";
import { useData } from "../data";

// A task is called by its short name ("Hint text contrast") wherever a person reads it; its id stays in the
// address and behind a copy button. A task the planner has not named yet is called by its title.

export const taskName = (task: Pick<Task, "title"> & { name?: string | null }): string => task.name || task.title;

// A link to a task, by its name, for a place that holds only the task's id. Every place naming the same task
// shares one read of its row (data.ts). A task that cannot be read is still linked.
export function TaskName({ id, size = "sm" }: { id: string; size?: "xs" | "sm" }) {
  const { data: task } = useData(api.task(id));
  return <Anchor component={Link} to={`/tasks/${id}`} size={size} title={task?.title}>{task ? taskName(task) : "Open the task"}</Anchor>;
}

// The id, for whoever needs it in a command or a log search: copied, not read. what: the id's name, for one that is not
// the task's and stands beside its button.
export function CopyId({ id, what }: { id: string; what?: string }) {
  return (
    <CopyButton value={id}>
      {({ copied, copy }) => (
        <Tooltip label={copied ? "Copied" : what ? `Copy ${what}` : `Copy its ID, ${id}`} withArrow>
          <ActionIcon variant="subtle" color="gray" size="sm" onClick={copy} aria-label={`Copy ${what ?? "the task's ID"}`}>
            {copied ? <IconCheck size={14} /> : <IconCopy size={14} />}
          </ActionIcon>
        </Tooltip>
      )}
    </CopyButton>
  );
}
