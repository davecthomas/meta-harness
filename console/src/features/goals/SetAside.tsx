import { IssueLink } from "../../components/ui";
import { useEffect, useState } from "react";
import { Alert, Anchor, Button, Group, Paper, Stack, Text, UnstyledButton } from "@mantine/core";
import { IconChevronDown, IconChevronRight } from "@tabler/icons-react";
import { Link } from "react-router-dom";
import { api, refLabel, type IssueProgress } from "../../api";
import { ConfirmButton } from "../../components/ConfirmButton";
import { Said } from "../../components/Said";
import { errorText, ReadFailed } from "../../components/ReadFailed";
import { reloadNeeds } from "../overview/needsYou";
import type { LeftOut } from "./api";
import { goalChanged } from "./goalSync";
import { NeedButton } from "./needActions";

// A planner's reason as a sentence of its own.
const sentence = (text: string): string => {
  const said = text.charAt(0).toUpperCase() + text.slice(1);
  return /[.!?]$/.test(said) ? said : `${said}.`;
};

function Item({ goalId, issue, ended, onChanged }: { goalId: string; issue: IssueProgress; ended: boolean; onChanged: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const name = issue.title || refLabel(issue.ref);
  const retry = async () => {
    await api.retrySetAside(goalId, issue.ref);
    void reloadNeeds();
    goalChanged(goalId);
    onChanged();
  };
  async function press() {
    setBusy(true);
    setError(null);
    try {
      await retry();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  }
  // What the button does, named by the planner from why the issue was set aside (planner/actions.py).
  const label = issue.set_aside_button || "Run it";
  // flexShrink 0: the row's text wraps and the button keeps its whole label.
  const button = { size: "xs", variant: "default", "aria-label": `${label}: ${name}`, style: { flexShrink: 0 } } as const;
  return (
    <div>
      <Group justify="space-between" wrap="nowrap" align="flex-start">
        <div style={{ minWidth: 0 }}>
          <Text size="sm" fw={500}>
            {issue.task_id ? <Anchor component={Link} to={`/tasks/${issue.task_id}`} size="sm">{name}</Anchor> : name}{" "}
            <IssueLink issueRef={issue.ref} mono />
          </Text>
          {/* The hold's sentence as the planner serves it, naming the button beside it; the recorded reason otherwise. */}
          <Text size="sm" component="div">{issue.held_said ? <Said served={issue.held_said} raw={issue.set_aside!} inline /> : sentence(issue.set_aside!)}</Text>
        </div>
        {issue.set_aside_retry && (issue.task_id ? (
          <Button {...button} loading={busy} onClick={() => void press()}>{label}</Button>
        ) : (
          // It was held for a person to decide about, so why is read before it runs.
          <ConfirmButton
            {...button}
            label={label}
            title={`Run ${name}?`}
            says={`${sentence(issue.set_aside!)} Running it starts an agent on the issue's text as it is now.${ended ? " This reopens the goal." : ""}`}
            confirm="Run it"
            onConfirm={retry}
          />
        ))}
      </Group>
      {error && <Alert color="red" variant="light" mt="xs">{error}</Alert>}
    </div>
  );
}

// On the goal's page: what the goal goes on without, or ended without. Which issues those are is the planner's
// to decide (planner/aside.py). It sits below the Board, Graph and Table, which matter more, folded
// under its count, and opens with a click.
export function SetAsideIssues({ goalId, issues, ended, onChanged }: { goalId: string; issues: IssueProgress[]; ended: boolean; onChanged: () => void }) {
  const aside = issues.filter((i) => i.set_aside);
  const [left, setLeft] = useState<LeftOut | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [open, setOpen] = useState(false);
  // Read again when the goal's issues or status change: its page reads those on every change to the goal.
  useEffect(() => {
    let current = true;
    api.leftOut(goalId).then(
      (found) => { if (current) { setLeft(found); setFailed(null); } },
      (err) => { if (current) setFailed(errorText(err)); },
    );
    return () => { current = false; };
  }, [goalId, issues, ended]);
  const plan = left?.plan ?? [];
  const bases = left?.bases ?? [];
  const count = aside.length + plan.length + bases.length;
  if (!count) return failed ? <ReadFailed what="what this goal set aside" error={failed} /> : null;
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
          {failed && <ReadFailed what="the rest of what this goal set aside" error={failed} />}
          {bases.map((base) => (
            <Group key={base.what} justify="space-between" wrap="nowrap" align="flex-start">
              <Text size="sm">{base.what}</Text>
              <NeedButton need={base} planning={false} goalId={goalId} label={null} onDone={onChanged} />
            </Group>
          ))}
          {plan.map((part) => (
            <div key={part.name}>
              <Text size="sm" fw={500}>{part.title}</Text>
              <Text size="sm">Left out of the plan. {sentence(part.why)}</Text>
            </div>
          ))}
          {aside.map((issue) => (
            <Item key={issue.ref} goalId={goalId} issue={issue} ended={ended} onChanged={onChanged} />
          ))}
        </Stack>
      )}
    </Paper>
  );
}
