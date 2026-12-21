import { AsWritten, Said } from "../../components/Said";
import { useState } from "react";
import { Anchor, Code, Collapse, Group, Stack, Text } from "@mantine/core";
import { Link } from "react-router-dom";
import type { Diagnosis, Task } from "../../api";
import { moneyText } from "../../display";
import { Remedies } from "./Remedies";
import { offeredMoves, TaskMoves } from "./TaskManagerPanel";

// Failed work, said once per kind of failure: what went wrong, why, what to do, the tasks it covers, and the
// action that fixes them all. Ten tasks that failed the same way are one message with one Retry, not ten
// copies of an error. A goal's page and the Overview both show their failures this way.

// One thing that failed: a task, or an issue the planner refused, which has no task. What went wrong is the
// server's (supervisor/explain.py): a task's standing.diagnosis, an issue's diagnosis.
export interface FailedItem {
  key: string;
  name: string;
  taskId?: string | null;
  issueRef?: string;
  diagnosis?: Diagnosis | null;
  // Whether a retry from here is offered for it: the list of needs asks for one (needsYou.ts).
  retry?: boolean;
  // The task's row, once the page has read it: alone in its group, it offers its own served moves, and a retry
  // sends its spend limit. With no row a retry sends none, and the task keeps its own (Remedies.tsx retryLimit).
  task?: Task | null;
}

// The needs (planner/actions.py) about work that failed, which a retry from here answers: a failed task's, and
// a review no fix settled.
export const FAILED_NEEDS = ["retry", "settle_review"];

export interface FailureGroup {
  diagnosis: Diagnosis;
  items: FailedItem[];
}

// The items by what went wrong, in the order each kind first appears. An item with nothing wrong is left out.
export function groupFailures(items: FailedItem[]): FailureGroup[] {
  const found = new Map<string, FailureGroup>();
  for (const item of items) {
    const diagnosis = item.diagnosis;
    if (!diagnosis) continue;
    const group = found.get(diagnosis.kind);
    if (group) group.items.push(item);
    else found.set(diagnosis.kind, { diagnosis, items: [item] });
  }
  return [...found.values()];
}

function Failure({ group, onChanged }: { group: FailureGroup; onChanged?: () => void }) {
  const [open, setOpen] = useState(false);
  const { diagnosis, items } = group;
  const retryable = items.flatMap((i) => (i.taskId && i.retry ? [{ id: i.taskId, task: i.task }] : []));
  const single = items.length === 1 ? items[0] : null;
  return (
    <Stack gap={4} data-testid={`failure-${diagnosis.kind.split(":")[0]}`}>
      {/* What failed comes first, so the lines under it are about something the reader can name. */}
      <Group gap="xs" style={{ rowGap: 2 }}>
        {items.map((i) => (i.taskId
          ? <Anchor key={i.key} component={Link} to={`/tasks/${i.taskId}`} size="sm" fw={600}>{i.name}</Anchor>
          : <Text key={i.key} span size="sm" fw={600}>{i.name}</Text>))}
      </Group>
      <Text size="sm">
        <Said raw={diagnosis.summary} inline />{items.length > 1 && <Text span c="dimmed"> ({items.length} tasks)</Text>}
      </Text>
      <Text size="sm"><Said raw={diagnosis.cause} inline /></Text>
      <Text size="sm"><Text span fw={600}>What to do:</Text> <Said raw={diagnosis.fix} inline /></Text>
      <Group gap="sm">
        {single?.task?.standing?.recommended ? (
          <TaskMoves task={single.task} moves={offeredMoves(single.task)} onChanged={onChanged} />
        ) : (
          <Remedies
            diagnosis={diagnosis}
            tasks={retryable.length ? retryable : single?.taskId ? [{ id: single.taskId, task: single.task }] : []}
            retry={retryable.length > 0}
            issueRef={single?.issueRef}
            onChanged={onChanged}
          />
        )}
        {diagnosis.detail && (
          <Anchor component="button" type="button" size="xs" c="dimmed" onClick={() => setOpen((o) => !o)} aria-expanded={open}>
            {open ? "Hide the recorded error" : "Show the recorded error"}
          </Anchor>
        )}
      </Group>
      <Collapse expanded={open}>
        <AsWritten><Code block>{moneyText(diagnosis.detail)}</Code></AsWritten>
      </Collapse>
    </Stack>
  );
}

export function FailureGroups({ groups, onChanged }: { groups: FailureGroup[]; onChanged?: () => void }) {
  return (
    <Stack gap="md">
      {groups.map((group) => <Failure key={group.diagnosis.kind} group={group} onChanged={onChanged} />)}
    </Stack>
  );
}
