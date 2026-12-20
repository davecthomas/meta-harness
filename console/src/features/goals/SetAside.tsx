import { IssueLink } from "../../components/ui";
import { useState } from "react";
import { Anchor, Group, Paper, Stack, Text, UnstyledButton } from "@mantine/core";
import { IconChevronDown, IconChevronRight } from "@tabler/icons-react";
import { Link } from "react-router-dom";
import { api, refLabel, type IssueProgress } from "../../api";
import { Said } from "../../components/Said";
import { ReadFailed } from "../../components/ReadFailed";
import type { LeftOut } from "./api";
import { NeedButton } from "./needActions";
import { useData } from "../../data";
import { SetAsideButton } from "./SetAsideButton";

// A planner's reason as a sentence of its own.
const sentence = (text: string): string => {
  const said = text.charAt(0).toUpperCase() + text.slice(1);
  return /[.!?]$/.test(said) ? said : `${said}.`;
};

// Why an issue was set aside: the hold's sentence as the planner serves it, naming the button beside it; the
// recorded reason otherwise.
export function SetAsideWhy({ issue }: { issue: IssueProgress }) {
  return <Text size="sm" component="div">{issue.held_said ? <Said served={issue.held_said} raw={issue.set_aside!} inline /> : sentence(issue.set_aside!)}</Text>;
}

function Item({ goalId, issue, readOnly, onChanged }: { goalId: string; issue: IssueProgress; readOnly: boolean; onChanged: () => void }) {
  const name = issue.title || refLabel(issue.ref);
  return (
    <Group justify="space-between" wrap="nowrap" align="flex-start">
      <div style={{ minWidth: 0 }}>
        <Text size="sm" fw={500}>
          {issue.task_id ? <Anchor component={Link} to={`/tasks/${issue.task_id}`} size="sm">{name}</Anchor> : name}{" "}
          <IssueLink issueRef={issue.ref} mono />
        </Text>
        <SetAsideWhy issue={issue} />
      </div>
      {/* The row says why it was set aside, so the press does the whole job and asks nothing more. */}
      {!readOnly && <SetAsideButton goalId={goalId} issue={issue} onDone={onChanged} />}
    </Group>
  );
}

// On the goal's page: what the goal goes on without, or ended without. Which issues those are is the planner's
// to decide (planner/aside.py). It sits below the Board, Graph and Table, which matter more, folded
// under its count, and opens with a click. readOnly: the viewer may not change the goal, so no row has a button.
export function SetAsideIssues({ goalId, issues, readOnly, onChanged }: { goalId: string; issues: IssueProgress[]; readOnly: boolean; onChanged: () => void }) {
  const aside = issues.filter((i) => i.set_aside);
  // Read through the store, again whenever the goal, its plan or its issues change.
  const read = useData(api.leftOut(goalId));
  const left: LeftOut | null = read.data;
  const failed = read.error;
  const [open, setOpen] = useState(false);
  const plan = left?.plan ?? [];
  const bases = left?.bases ?? [];
  const count = aside.length + plan.length + bases.length;
  if (!count) return failed ? <ReadFailed what="what this goal set aside" error={failed} more={read.more} /> : null;
  return (
    <Paper withBorder p="md" radius="md" mt="md" data-testid="set-aside">
      <UnstyledButton onClick={() => setOpen((now) => !now)} aria-expanded={open}>
        <Group gap={6} wrap="nowrap">
          {open ? <IconChevronDown size={16} aria-hidden /> : <IconChevronRight size={16} aria-hidden />}
          <Text fw={600}>Set aside ({count})</Text>
        </Group>
      </UnstyledButton>
      {open && (
        <Stack gap="sm" mt="xs">
          {failed && <ReadFailed what="the rest of what this goal set aside" error={failed} more={read.more} />}
          {bases.map((base) => (
            <Group key={base.what} justify="space-between" wrap="nowrap" align="flex-start">
              <Text size="sm">{base.what}</Text>
              {!readOnly && <NeedButton need={base} planning={false} goalId={goalId} label={null} onDone={onChanged} />}
            </Group>
          ))}
          {plan.map((part) => (
            <div key={part.name}>
              <Text size="sm" fw={500}>{part.title}</Text>
              <Text size="sm">Left out of the plan. {sentence(part.why)}</Text>
            </div>
          ))}
          {aside.map((issue) => (
            <Item key={issue.ref} goalId={goalId} issue={issue} readOnly={readOnly} onChanged={onChanged} />
          ))}
        </Stack>
      )}
    </Paper>
  );
}
