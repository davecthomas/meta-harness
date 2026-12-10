import { Said } from "../../components/Said";
import { errorText } from "../../components/ReadFailed";
import { useEffect, useState } from "react";
import { Alert, Anchor, Button, Group, NumberInput, Stack, Text } from "@mantine/core";
import { IconCoin } from "@tabler/icons-react";
import { Link } from "react-router-dom";
import { api, type Task } from "../../api";
import { ConfirmButton } from "../../components/ConfirmButton";
import { RaiseGoalBudget } from "../goals/budget";
import type { BudgetResume } from "../goals/api";
import { useBudgetAnswer } from "./budgetAnswer";
import { offers } from "./TaskManagerPanel";
import { notMoved } from "../../client";
import { notMovedSend } from "../../action";

const usd = (value: string | number) => `$${Number(value).toFixed(2)}`;

// A running task held for budget says so at the top of its page and asks: raise the limit and carry on, or
// end the task. A hold for the goal's budget has a field for the goal's new budget, which raises it and tells
// the task to look again; the task also looks again by itself within five minutes, or at once with Look again now.
// Once an answer is accepted, a line says what was sent until the task's workflow has taken it
// (useBudgetAnswer): the task then waits no more, or the alert comes back with the reason the workflow wrote.
export function BudgetHold({ task, onAnswered }: { task: Task; onAnswered: (task: Task) => void }) {
  const current = Number(task.max_usd ?? 0);
  // What the hold asks for, when the service could say: enough for the run that cannot start.
  const asked = task.budget_request?.for === "task" && task.budget_request.to_usd ? task.budget_request : null;
  // The Task Manager is about to raise the limit itself: the raise buttons and the field are hidden. Once it has
  // not within 2 minutes, they come back with the reason (the service works out which, as the Task Manager does).
  const manager = task.budget_request?.manager ?? null;
  const [limit, setLimit] = useState<number | string>(asked ? Number(asked.to_usd) : Math.ceil(current * 1.5) || 10);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const reread = () => void notMoved(api.task(task.id)).then(onAnswered, () => undefined);
  const { sent, send } = useBudgetAnswer(task, reread);
  // A raised limit, or a new request, starts the field again from what the hold now asks for.
  const askedTo = asked?.to_usd;
  useEffect(() => {
    setLimit(askedTo ? Number(askedTo) : Math.ceil(current * 1.5) || 10);
  }, [current, askedTo]);
  // While the Task Manager is about to raise, read the task again when its 2 minutes end, so the buttons come
  // back on an open page if the raise never happened.
  const raising = manager?.raising === true;
  const until = manager?.until;
  useEffect(() => {
    if (!raising) return;
    const end = until ? Date.parse(until) : NaN;
    const wait = Number.isNaN(end) ? 120_000 : Math.max(0, end - Date.now());
    const timer = setTimeout(reread, wait + 1000);
    return () => clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [raising, until, task.id]);
  // Shown while the served moves offer an answer to the hold (moves.served), or while the Task Manager is about to
  // raise it (its words are shown then): none where Muxxy raises the limit or ends the hold itself at the goal's
  // autonomy. Which budget it is is served too: the request's own `for`.
  const raises = offers(task, "raise_task_budget");
  if (!raises && !offers(task, "end_task") && !raising) return null;
  const forGoal = task.budget_request?.for === "goal" && task.goal_id !== null;

  if (sent) {
    return (
      <Group gap="xs" mb="md" wrap="nowrap" role="status" data-testid="budget-answer-sent">
        <IconCoin size={18} />
        <Text size="sm">{sent.says}</Text>
      </Group>
    );
  }

  async function answer(action: "raise" | "end", max_usd?: number) {
    setBusy(true);
    setError(null);
    try {
      const answered = await notMovedSend(api.decideBudget(task.id, action, max_usd));
      onAnswered(answered);
      send(
        action === "end"
          ? "You ended the task. It stops at its next step."
          : max_usd
            ? `You raised the limit to ${usd(max_usd)}. The task continues at its next step.`
            : "The task is checking the goal's budget again. It continues at its next step if the budget allows it.",
        answered.updated_at,
      );
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  }

  // The goal's budget is raised. The goal tells its held tasks to look again, but one it could not tell
  // (not in tasks_told) would wait for its own recheck, with no answer to write the hold again: this task is
  // then asked to look again itself, and the alert stays if that fails.
  async function goalRaised(resumed: BudgetResume) {
    const says = `You raised the goal's budget to ${usd(resumed.to)}. The task continues at its next step.`;
    if (resumed.tasks_told.includes(task.id)) {
      send(says, task.updated_at);
      reread();
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const answered = await notMovedSend(api.decideBudget(task.id, "raise"));
      onAnswered(answered);
      send(says, answered.updated_at);
    } catch (err) {
      setError(`You raised the goal's budget to ${usd(resumed.to)}, but Muxxy could not tell the task to check it again: ${errorText(err)}. Press Check the budget again.`);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Alert
      color="orange"
      title={asked ? `Waiting on you: this task needs $${Number(asked.add_usd).toFixed(2)} more` : "Waiting on you: this task is out of budget"}
      icon={<IconCoin size={18} />}
      mb="md"
      role="alert"
    >
      <Stack gap="sm">
        <Text size="sm"><Said served={task.said} raw={task.status_reason} inline /></Text>
        {forGoal ? (
          <Stack gap="sm">
            {/* Raises the goal's budget here, which tells this task to look again. */}
            <RaiseGoalBudget
              goalId={task.goal_id!}
              onResumed={(resumed) => void goalRaised(resumed)}
            />
            <Group gap="sm" align="center">
              <Anchor component={Link} to={`/goals/${task.goal_id}`} size="sm">Open the goal</Anchor>
              <Button size="xs" variant="light" loading={busy} onClick={() => void answer("raise")}>Check the budget again</Button>
              <ConfirmButton
                size="xs"
                variant="light"
                color="red"
                disabled={busy}
                label="End the task"
                title="End this task?"
                says="The task ends without starting another run. A pull request it opened stays open. You can start it again with Retry on the task's page."
                confirm="End the task"
                cancel="Keep it waiting"
                onConfirm={() => answer("end")}
              />
            </Group>
          </Stack>
        ) : !raises ? (
          // The run needs more than one task may spend, so a raise would be refused: say so, with what can be done.
          <Stack gap="sm" data-testid="over-ceiling">
            <Text size="sm">
              The task needs {asked ? `a limit of $${Number(asked.to_usd).toFixed(2)}` : "a higher limit"}. That is more than {asked?.ceiling_usd ? `the $${Number(asked.ceiling_usd).toFixed(2)}` : "what"} a single task may spend, so you cannot raise it here.
              If you end the task, a pull request it opened stays open, and you can retry it later.
            </Text>
            <Group gap="sm" align="center">
              <ConfirmButton
                variant="light"
                color="red"
                disabled={busy}
                label="End the task"
                title="End this task?"
                says="The task ends without starting another run. A pull request it opened stays open. You can start it again with Retry on the task's page."
                confirm="End the task"
                cancel="Keep it waiting"
                onConfirm={() => answer("end")}
              />
              <Anchor component={Link} to="/config?kind=task_policy" size="sm">Change what one task may spend</Anchor>
            </Group>
          </Stack>
        ) : manager?.raising ? (
          <Stack gap="sm" data-testid="manager-raising">
            <Text size="sm">{manager.says}</Text>
            <Group gap="sm" align="center">
              <ConfirmButton
                variant="light"
                color="red"
                disabled={busy}
                label="End the task"
                title="End this task?"
                says="The task ends without starting another run. A pull request it opened stays open. You can start it again with Retry on the task's page."
                confirm="End the task"
                cancel="Keep it waiting"
                onConfirm={() => answer("end")}
              />
            </Group>
          </Stack>
        ) : (
          <Group gap="sm" align="flex-end">
            {manager && <Text size="sm" w="100%" data-testid="manager-not-raised">{manager.says}</Text>}
            {asked && (
              // The request itself, granted in one click: enough for the run that cannot start, in whole dollars.
              <Button loading={busy} data-testid="grant-request" onClick={() => void answer("raise", Number(asked.to_usd))}>
                Add ${Number(asked.add_usd).toFixed(2)} (new limit ${Number(asked.to_usd).toFixed(2)})
              </Button>
            )}
            <NumberInput
              label={asked ? "Or set another limit" : "New spend limit"}
              description={`The limit is $${current.toFixed(2)} now. It covers all of the task's runs.`}
              prefix="$"
              min={0}
              decimalScale={2}
              value={limit}
              onChange={setLimit}
              w={220}
            />
            <Button variant={asked ? "default" : "filled"} loading={busy} disabled={!(Number(limit) > current)} onClick={() => void answer("raise", Number(limit))}>
              Raise the limit and carry on
            </Button>
            <ConfirmButton
                variant="light"
                color="red"
                disabled={busy}
                label="End the task"
                title="End this task?"
                says="The task ends without starting another run. A pull request it opened stays open. You can start it again with Retry on the task's page."
                confirm="End the task"
                cancel="Keep it waiting"
                onConfirm={() => answer("end")}
              />
          </Group>
        )}
        {error && <Text size="sm" c="red">{error}</Text>}
        <Text size="sm" c="dimmed">If you do not answer, the task waits up to a day and then ends. While it waits, it still counts as a running task.</Text>
      </Stack>
    </Alert>
  );
}
