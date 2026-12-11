import { Said } from "../../components/Said";
import { useEffect, useState } from "react";
import { Alert, Anchor, Group, NumberInput, Stack, Text } from "@mantine/core";
import { IconCoin } from "@tabler/icons-react";
import { Link } from "react-router-dom";
import { api, type Task } from "../../api";
import { ConfirmButton } from "../../components/ConfirmButton";
import { ActionButton } from "../../components/ActionButton";
import { Failed } from "../../components/Failed";
import { ApiError } from "../../client";
import { useAction, type Run } from "../../action";
import { readNow } from "../../data";
import { RaiseGoalBudget } from "../goals/budget";
import type { BudgetResume } from "../goals/api";
import { useBudgetAnswer } from "./budgetAnswer";
import { offers } from "./TaskManagerPanel";

const usd = (value: string | number) => `$${Number(value).toFixed(2)}`;

// A running task held for budget says so at the top of its page and asks: raise the limit and carry on, or
// end the task. A hold for the goal's budget has a field for the goal's new budget, which raises it and tells
// the task to look again; the task also looks again by itself within five minutes, or at once with Look again now.
// Once an answer is accepted, a line says what was sent until the task's workflow has taken it
// (useBudgetAnswer): the task then waits no more, or the alert comes back with the reason the workflow wrote.
// Each answer's control is busy from the press until the page shows the task it answers, with a failure beside it
// (action.ts); while one is busy, the others wait.
export function BudgetHold({ task }: { task: Task }) {
  const current = Number(task.max_usd ?? 0);
  // What the hold asks for, when the service could say: enough for the run that cannot start.
  const asked = task.budget_request?.for === "task" && task.budget_request.to_usd ? task.budget_request : null;
  // The Task Manager is about to raise the limit itself: the raise buttons and the field are hidden. Once it has
  // not within 2 minutes, they come back with the reason (the service works out which, as the Task Manager does).
  const manager = task.budget_request?.manager ?? null;
  const [limit, setLimit] = useState<number | string>(asked ? Number(asked.to_usd) : Math.ceil(current * 1.5) || 10);
  const checking = useAction();
  const granting = useAction();
  const raising_ = useAction();
  // The goal's budget was raised: telling this task to look again, when the goal could not.
  const telling = useAction();
  const busy = checking.busy || granting.busy || raising_.busy || telling.busy;
  // Through the store, so every part showing the task shows what it reads.
  const reread = () => void readNow(api.task(task.id));
  const { sent, send } = useBudgetAnswer(task);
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

  // An answer to the hold: its send, then the line that says what was sent until the workflow takes it.
  const answer = (action: "raise" | "end", max_usd?: number) => async (run: Run) => {
    const answered = await run(api.decideBudget(task.id, action, max_usd));
    send(
      action === "end"
        ? "You ended the task. It stops at its next step."
        : max_usd
          ? `You raised the limit to ${usd(max_usd)}. The task continues at its next step.`
          : "The task is checking the goal's budget again. It continues at its next step if the budget allows it.",
      answered.updated_at,
    );
  };

  // The goal's budget is raised. The goal tells its held tasks to look again, but one it could not tell
  // (not in tasks_told) would wait for its own recheck, with no answer to write the hold again: this task is
  // then asked to look again itself, and the alert stays if that fails.
  const goalRaised = (resumed: BudgetResume) => async (run: Run) => {
    const says = `You raised the goal's budget to ${usd(resumed.to)}. The task continues at its next step.`;
    if (resumed.tasks_told.includes(task.id)) {
      send(says, task.updated_at);
      reread();
      return;
    }
    try {
      const answered = await run(api.decideBudget(task.id, "raise"));
      send(says, answered.updated_at);
    } catch (err) {
      // The goal's raise went through: the failure says so. The error itself goes on, so its next step is said
      // as for any failed send (action.ts).
      if (err instanceof ApiError) err.detail = `You raised the goal's budget to ${usd(resumed.to)}, but Muxxy could not tell the task to check it again: ${err.detail.replace(/\.$/, "")}. Press Check the budget again.`;
      throw err;
    }
  };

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
              onResumed={(resumed) => void telling.act(goalRaised(resumed))}
            />
            <Group gap="sm" align="center">
              <Anchor component={Link} to={`/goals/${task.goal_id}`} size="sm">Open the goal</Anchor>
              <ActionButton size="xs" variant="light" action={checking} disabled={busy} doing="Checking…" run={answer("raise")}>Check the budget again</ActionButton>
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
                onConfirm={answer("end")}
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
                onConfirm={answer("end")}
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
                onConfirm={answer("end")}
              />
            </Group>
          </Stack>
        ) : (
          <Group gap="sm" align="flex-end">
            {manager && <Text size="sm" w="100%" data-testid="manager-not-raised">{manager.says}</Text>}
            {asked && (
              // The request itself, granted in one click: enough for the run that cannot start, in whole dollars.
              <ActionButton action={granting} disabled={busy} data-testid="grant-request" doing="Adding…" run={answer("raise", Number(asked.to_usd))}>
                Add ${Number(asked.add_usd).toFixed(2)} (new limit ${Number(asked.to_usd).toFixed(2)})
              </ActionButton>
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
            <ActionButton variant={asked ? "default" : "filled"} action={raising_} disabled={busy || !(Number(limit) > current)} doing="Raising…" run={answer("raise", Number(limit))}>
              Raise the limit and carry on
            </ActionButton>
            <ConfirmButton
                variant="light"
                color="red"
                disabled={busy}
                label="End the task"
                title="End this task?"
                says="The task ends without starting another run. A pull request it opened stays open. You can start it again with Retry on the task's page."
                confirm="End the task"
                cancel="Keep it waiting"
                onConfirm={answer("end")}
              />
          </Group>
        )}
        {telling.failed && <Failed failure={telling.failed} />}
        <Text size="sm" c="dimmed">If you do not answer, the task waits up to a day and then ends. While it waits, it still counts as a running task.</Text>
      </Stack>
    </Alert>
  );
}
