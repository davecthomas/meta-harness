import { useState } from "react";
import { Alert, Anchor, Badge, Button, Collapse, Group, Loader, Paper, Stack, Text } from "@mantine/core";
import { IconArrowRight, IconBulb, IconPlus } from "@tabler/icons-react";
import { Link, useNavigate } from "react-router-dom";
import { api } from "../../api";
import { CommandButton } from "../../components/CommandButton";
import { VoiceMark } from "../../components/Voice";
import { Said } from "../../components/Said";
import { useData } from "../../data";
import { beingWritten } from "../narratives/api";
import { AUTONOMY, approvesItself, type Autonomy } from "./autonomy";
import type { NextStep } from "./api";
import { GOAL } from "./goalCommands";
import { usd } from "../../money";

export type { NextStep, NextStepsRead } from "./api";

// New goal at its description, filled in from the goal it follows on from (NewGoal reads `follow`).
export function followOnAddress(goalId: string): string {
  return `/goals/new?step=3&from=describe&follow=${encodeURIComponent(goalId)}`;
}

function Step({ step, goalId, onStarted }: { step: NextStep; goalId: string; onStarted: (goalId: string) => void }) {
  const [shown, setShown] = useState(false);

  return (
    <Paper withBorder p="sm" radius="md" data-testid="next-step">
      <Group justify="space-between" align="flex-start" wrap="wrap" gap="sm">
        <Stack gap={2} style={{ flex: "1 1 320px" }}>
          <Text fw={650}>{step.title}</Text>
          <div><Said raw={step.why} /></div>
          <Anchor component="button" type="button" size="sm" style={{ alignSelf: "flex-start" }} aria-expanded={shown} onClick={() => setShown((now) => !now)}>
            {shown ? "Hide the goal this would start" : "Show the goal this would start"}
          </Anchor>
          <Collapse expanded={shown}>
            <Text size="sm" c="dimmed" style={{ whiteSpace: "pre-wrap" }} data-testid="next-step-statement">{step.statement}</Text>
          </Collapse>
        </Stack>
        {step.goal ? (
          <Group gap="xs" wrap="nowrap">
            <Badge variant="light" color="gray">{step.goal.status}</Badge>
            <Anchor component={Link} to={`/goals/${step.goal.id}`} size="sm">Open the goal started from this</Anchor>
          </Group>
        ) : (
          // Busy until every page counting what needs the operator shows the new goal's plan, then on to the goal.
          <CommandButton
            command={GOAL.next_step}
            given={{ goal: goalId, step: step.id }}
            size="sm"
            color="teal"
            doing="Starting…"
            rightSection={<IconArrowRight size={16} />}
            onDone={(started) => onStarted(started.goal_id)}
          />
        )}
      </Group>
    </Paper>
  );
}

// What the planner would do next, at the head of a goal's page under its update. ended: the goal is met or
// canceled, so its next steps are asked for, and written, as the page opens. A running goal shows what is
// stored and writes none until the operator asks: its work is not done, and each writing is a model call.
// planning: the goal's plan is not approved yet, so there is nothing to carry on from: only where the goal
// came from is said.
// autonomy: this goal's level, which a goal started here takes with its other settings.
export function NextSteps({ goalId, ended, planning = false, autonomy = "standard" }: { goalId: string; ended: boolean; planning?: boolean; autonomy?: Autonomy }) {
  const [asked, setAsked] = useState(false);
  const navigate = useNavigate();
  const writes = ended || asked;
  // Read through the store, again whenever the goal changes, its steps' writing included.
  const stored = useData(api.nextSteps(goalId, writes));
  // A writing that fails sends no change of the goal: steps being written are read on a pace until they are there.
  const writing = beingWritten(stored);
  useData(writing ? api.nextSteps(goalId, writes, true) : null);
  const read = stored.data;
  // A running goal's page asked for nothing: a read that fails there is not worth a red box.
  const error = writes ? stored.error : null;

  if (!read && !error) return null;
  // An answer that is not the steps (a page over an API that does not serve them) shows nothing.
  if (read && !Array.isArray(read.steps)) return null;
  // An ended goal always offers a follow-on goal, so its panel shows with no step to recommend.
  if (read && !ended && !read.enabled && !read.continues && !read.steps.length) return null;
  const steps = read?.steps ?? [];
  const written = !!read?.written_at;
  // With no steps kept and none written now (turned off, over the day's limit, or failed), the read says why.
  const none = !steps.length && !writing && !read?.stale ? read?.why ?? "" : "";
  const continues = read?.continues && (
    <Text size="sm" data-testid="next-steps-continues">
      This goal continues <Anchor component={Link} to={`/goals/${read.continues.id}`}>{read.continues.title}</Anchor>.
    </Text>
  );
  if (planning) return continues ? <Paper withBorder p="sm" mb="md" data-testid="next-steps">{continues}</Paper> : null;
  // A running goal that has been given no steps keeps to one line: the offer, and the button that asks.
  if (!ended && !steps.length && !writing && !error && !none) {
    return (
      <Paper withBorder p="sm" mb="md" data-testid="next-steps">
        <Group justify="space-between" wrap="wrap" gap="sm">
          <Stack gap={2}>
            <Text size="sm"><Text span fw={650}>Next steps. </Text>{written ? "I found nothing in this goal's records that calls for more work yet." : "When this goal ends, I'll suggest what to do next."}</Text>
            {continues}
          </Stack>
          {read?.enabled && (
            <Button size="xs" variant="default" color="teal" leftSection={<IconBulb size={14} />} onClick={() => setAsked(true)}>
              {written ? "Suggest again" : "Suggest next steps now"}
            </Button>
          )}
        </Group>
      </Paper>
    );
  }

  return (
    <Paper withBorder p="lg" mb="md" radius="md" data-testid="next-steps" style={{ borderLeft: "5px solid var(--mantine-color-teal-6)" }}>
      <Group justify="space-between" align="flex-start" wrap="nowrap">
        <Group gap="sm" wrap="nowrap" align="flex-start">
          <VoiceMark who="planner" size={38} />
          <Stack gap={2}>
            <Text size="xs" tt="uppercase" fw={700} c="teal" style={{ letterSpacing: 0.4 }}>Next steps</Text>
            <Text size="lg" fw={650} lh={1.3}>
              {steps.length ? "If I carried this work on, here is what I would do next." : "What I would do next if I carried this work on."}
            </Text>
          </Stack>
        </Group>
        {!ended && !asked && read?.enabled && (
          <Button size="xs" variant="default" color="teal" style={{ flexShrink: 0 }} leftSection={<IconBulb size={14} />} onClick={() => setAsked(true)}>
            Suggest again
          </Button>
        )}
        {ended && (
          <Button component={Link} to={followOnAddress(goalId)} size="xs" variant="default" color="teal" style={{ flexShrink: 0 }} leftSection={<IconPlus size={14} />}>
            Add follow-on goal
          </Button>
        )}
      </Group>
      <Stack gap="sm" pl={50} mt="xs">
        {continues}
        {writing && (
          <Group gap="xs" role="status" data-testid="next-steps-writing">
            <Loader size="xs" />
            <Text size="sm">I'm reading this goal's records to work out what comes next, which takes a few seconds.</Text>
          </Group>
        )}
        {error && <Alert color="red" variant="light" p="xs" role="alert">{error}</Alert>}
        {read?.stale && read.why && <div data-testid="next-steps-stale"><Text size="sm" c="dimmed" span>These are from before the goal's latest changes: </Text><Said raw={read.why} /></div>}
        {none && <div data-testid="next-steps-why"><Text size="sm" c="dimmed" span>No next steps to show yet: </Text><Said raw={none} /></div>}
        {steps.map((step) => <Step key={step.id} step={step} goalId={goalId} onStarted={(id) => navigate(`/goals/${id}`)} />)}
        {steps.length > 0 && (
          <Text size="sm" c="dimmed" data-testid="next-steps-says">
            A goal you start here uses this goal's repos and settings, with a budget of {usd(read?.budget_usd)}. Muxxy plans it first, which costs money. {approvesItself(autonomy) ? `At ${AUTONOMY[autonomy].label} it approves the plan itself and starts the tasks.` : "No task runs until you approve the plan."}
          </Text>
        )}
        {!steps.length && !writing && written && !error && (
          <Text size="sm" data-testid="next-steps-none">I found nothing in this goal's records that calls for more work.</Text>
        )}
      </Stack>
    </Paper>
  );
}
