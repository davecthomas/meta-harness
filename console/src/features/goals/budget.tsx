import { useState } from "react";
import { LabelTip } from "../../components/ui";
import { TIPS } from "../help/tips";
import { Anchor, Badge, Button, Group, Modal, NumberInput, Stack, Text } from "@mantine/core";
import { Link } from "react-router-dom";
import { IconCoin, IconPlayerPlay } from "@tabler/icons-react";
import { api, type BudgetAlertServed, type Goal } from "../../api";
import { buttonLabel, described } from "../../commands";
import { GOAL } from "./goalCommands";
import type { BudgetResume } from "./api";
import { ChangePencil } from "./ChangePencil";
import { budgetUnit } from "./watch";
import { useData } from "../../data";
import { ReadFailed } from "../../components/ReadFailed";
import { Failed } from "../../components/Failed";
import { useAction } from "../../action";
import { dollarInput, money, moneyShort, percent } from "../../display";
import { Offered, useAccess } from "../../access";
import { Notice, type NoticeAction, type Tone } from "../../components/Notice";

// A goal's budget in the console: where the goal stands against it, the two fields that say what it does when
// it is reached, the alert for a goal past it, and the one-step Resume that raises it.

// The most one goal may spend, for a field that sets a budget, and whether the person may raise it: the ceiling is
// in the task policy, so whoever changes that kind (a sysadmin). A ceiling not read yet, or that failed to read, is
// none: the server still refuses a budget above it on Save.
export function useCeiling(): { ceiling: number | null; raises: boolean } {
  const read = useData(api.budgetCeiling()).data;
  const raises = useAccess().changes("task_policy");
  const ceiling = read ? Number(read.ceiling_usd) : NaN;
  return { ceiling: Number.isFinite(ceiling) && ceiling > 0 ? ceiling : null, raises };
}

// How far past a budget the goal may be allowed to run, in percent, and still stop at or below the ceiling.
export function overageRoom(budget: number | string, ceiling: number): number {
  const amount = Number(budget);
  return amount > 0 ? Math.max(0, Math.floor((ceiling / amount - 1) * 100)) : 0;
}

// Whoever may raise it gets the link to the setting. Anyone else is told who can raise it.
export function RaiseCeiling({ raises }: { raises: boolean }) {
  return raises ? (
    <Anchor component={Link} to="/config?kind=task_policy" size="xs" data-testid="raise-ceiling">Raise the most one goal may spend</Anchor>
  ) : (
    <Text span size="xs" data-testid="raise-ceiling">A sysadmin can raise it.</Text>
  );
}

// Beside a save error that names the ceiling: the link for whoever may raise it, who is the one who can act on it.
export function CeilingRefused({ said }: { said: string }) {
  const { raises } = useCeiling();
  if (!raises || !said.includes("most one goal may spend")) return null;
  return <RaiseCeiling raises />;
}

// The line under a budget field: what the most is, and once the field is at it, how to raise it.
export function CeilingNote({ ceiling, reached, raises }: { ceiling: number | null; reached: boolean; raises: boolean }) {
  if (ceiling === null) return null;
  return (
    <Text span size="xs" data-testid="ceiling-note">
      {reached ? "That is the most one goal may spend. " : `Up to ${moneyShort(ceiling)}. `}
      {reached && <RaiseCeiling raises={raises} />}
    </Text>
  );
}

type Standing = BudgetAlertServed["state"];

// What the goal has spent, the one figure every page shows for it: what its tasks' runs cost (cost_usd, the
// total of its Spend window). Before that is read, the spend the planner recorded at its last look.
export function spentOf(goal: Pick<Goal, "spent_usd" | "cost_usd" | "budget_period">): number {
  // A watching goal's budget counts one month, so what it has spent is the month's, as the planner counts it.
  if (goal.budget_period === "month") return Number(goal.spent_usd ?? 0) || 0;
  return Number(goal.cost_usd ?? goal.spent_usd ?? 0) || 0;
}

// How the goal stands against its budget, as the planner serves it (planner/goal_moves.budget_alert). A goal
// read before the planner served it is taken as within its budget.
const WITHIN: BudgetAlertServed = { state: "ok", words: "", title: "", says: "" };
export function budgetOf(goal: Pick<Goal, "budget_alert">): BudgetAlertServed {
  return goal.budget_alert ?? WITHIN;
}

export const budgetColor = (standing: Standing) => (standing === "blocked" ? "red" : standing === "over" ? "orange" : "blue");
// The same, for the notice that says it (components/Notice.tsx).
const BUDGET_TONES: Partial<Record<Standing, Tone>> = { blocked: "error", over: "ask" };

// In a list: nothing for a goal within its budget, else how it stands.
const MARK: Record<Standing, string> = { ok: "", over: "over budget", blocked: "stopped by budget" };
export function BudgetMark({ goal }: { goal: Pick<Goal, "budget_alert"> }) {
  const { state } = budgetOf(goal);
  if (!MARK[state]) return null;
  return <Badge color={budgetColor(state)} variant="light" tt="none">{MARK[state]}</Badge>;
}

// The goal page's Budget row: the amount, and how far past it the goal may go, read-only. Every goal's budget stops
// it, at or below the most one goal may spend (budget_ceiling). Its pencil opens Change goal at step 4, where the
// budget is set and the overage sits under More. A goal that has ended has no pencil.
export function BudgetRow({ goal, readOnly }: { goal: Goal; readOnly: boolean }) {
  // A goal row with no overage of its own takes Default overage for a new goal, read only then.
  const served = useData(goal.max_usd && goal.budget_overage_percent === undefined ? api.settingDefaults() : null).data?.default_overage_percent;
  const pencil = !readOnly && <ChangePencil goalId={goal.id} step={4} what="budget" field="budget" />;
  if (!goal.max_usd) {
    return (
      <Group gap="xs" wrap="nowrap" align="center" data-testid="budget-row">
        <Text size="sm">None</Text>
        {pencil}
      </Group>
    );
  }
  const overage = goal.budget_overage_percent ?? served;
  return (
    <Group gap="md" wrap="wrap" align="center" data-testid="budget-row">
      <Group gap="xs" wrap="nowrap" align="center">
        <Text size="sm">{money(goal.max_usd)}{budgetUnit(goal)}</Text>
        {pencil}
      </Group>
      <Text size="sm" c="dimmed">&middot;</Text>
      <Group gap={6} wrap="nowrap" align="center">
        <Text size="xs" c="dimmed"><LabelTip label="Overage" info={TIPS.overage} /></Text>
        <Text size="sm">
          {overage === undefined ? "The default overage" : `${percent(overage)} over`}{goal.budget_block_at ? `, stops at ${money(goal.budget_block_at)}` : ""}
        </Text>
      </Group>
      {goal.budget_ceiling && (
        <Text size="xs" c="dimmed">The most one goal may spend is {money(goal.budget_ceiling)}</Text>
      )}
      {goal.budget_policy === "track" && (
        <Text size="sm" c="dimmed" w="100%">
          The budget policy only tracks spend, so this budget does not stop the goal for now. <Anchor component={Link} to="/config?kind=task_policy" size="sm">Task policy</Anchor>
        </Text>
      )}
    </Group>
  );
}

// Resume: raise the goal's budget so it can go on. It shows the budget a resume would set, which the operator
// may change before confirming. Given only a goal's id (a task's page, the Overview), it reads the goal when opened.
// The budget a resume would set: what the planner worked out, or before its first look at a goal past its budget,
// half as much again as is spent.
const suggested = (g: Goal) => Number(g.budget_resume_to ?? Math.ceil(Math.max(spentOf(g), Number(g.max_usd ?? 0)) * 1.5));

export function ResumeBudget(props: {
  goalId: string;
  goal?: Goal;
  onResumed?: (answer: BudgetResume) => void;
  size?: "xs" | "sm";
  variant?: string;
}) {
  const [opened, setOpened] = useState(false);
  // Given only the goal's id, the goal is read while the dialog is open.
  const read = useData(opened && !props.goal ? api.goal(props.goalId) : null);
  const goal = props.goal ?? read.data;
  // The amount typed, or null for the one a resume would set.
  const [typed, setTo] = useState<number | string | null>(null);
  const to = typed ?? (goal ? suggested(goal) : "");
  // A failed resume is said above the dialog's buttons, with what to do next (action.ts).
  const { busy, failed, act, clear } = useAction();
  const from = Number(goal?.max_usd ?? 0);

  function open() {
    setOpened(true);
    clear();
    setTo(null);
  }

  const confirm = () =>
    act(async (run) => {
      if (!goal) return;
      // Unchanged: the planner works the amount out again, and records how. Changed: the operator's amount.
      const own = goal.budget_resume_to === null || goal.budget_resume_to === undefined || Number(to) !== Number(goal.budget_resume_to);
      const answer = await run(described(GOAL.raise_budget, { goal: props.goalId, amount: own ? Number(to) : undefined }));
      setOpened(false);
      props.onResumed?.(answer);
    });

  return (
    <>
      <Button size={props.size} variant={props.variant} leftSection={<IconPlayerPlay size={16} />} onClick={open}>
        {buttonLabel(GOAL.raise_budget)}
      </Button>
      <Modal opened={opened} onClose={() => setOpened(false)} title={GOAL.raise_budget.asks.title}>
        <Stack gap="md">
          {goal && (
            <>
              <Text size="sm">
                The goal has spent {money(spentOf(goal))} of its {money(from)} budget. Raising the budget lets its tasks start and continue.
              </Text>
              <NumberInput
                label={`Raise the budget from ${money(from)} to`}
                description="This is what the goal has spent plus the likely cost of its unfinished issues. You can change it."
                {...dollarInput()}
                min={0}
                decimalScale={2}
                value={to}
                onChange={setTo}
              />
            </>
          )}
          {!goal && read.error && <ReadFailed what="the goal" error={read.error} more={read.more} retries="Close this and press Raise budget to try again." />}
          {failed && <Failed failure={failed} />}
          <Group justify="flex-end">
            <Button variant="default" onClick={() => setOpened(false)}>Cancel</Button>
            <Button loading={busy} disabled={!goal || !(Number(to) > from)} onClick={() => void confirm()}>
              Raise to {money(to || 0)} and carry on
            </Button>
          </Group>
        </Stack>
      </Modal>
    </>
  );
}

// On a task's page, where the task waits for its goal's budget: the goal's budget and spend, a field holding the
// budget a resume would set, and one button that raises it. No dialog: the task's own limit is raised the same way.
export function RaiseGoalBudget(props: { goalId: string; onResumed?: (answer: BudgetResume) => void }) {
  const read = useData(api.goal(props.goalId));
  const goal = read.data;
  // The amount typed, or null for the one a resume would set.
  const [typed, setTo] = useState<number | string | null>(null);
  const to = typed ?? (goal ? suggested(goal) : "");
  // A failed raise is said under the field, with what to do next (action.ts).
  const { busy, failed, act } = useAction();
  const { ceiling, raises } = useCeiling();
  if (!goal) return read.error ? <ReadFailed what="the goal's budget" error={read.error} more={read.more} /> : null;
  const from = Number(goal.max_usd ?? 0);

  const raise = () =>
    act(async (run) => {
      // Unchanged: the planner works the amount out again, and records how. Changed: the operator's amount.
      const own = goal.budget_resume_to == null || Number(to) !== Number(goal.budget_resume_to);
      // Sent first, on its own line: inside `onResumed?.(…)` it would not be sent at all when no onResumed is given.
      const answer = await run(described(GOAL.raise_budget, { goal: props.goalId, amount: own ? Number(to) : undefined }));
      props.onResumed?.(answer);
    });

  return (
    <Stack gap={4}>
      <Group gap="sm" align="flex-end">
        <NumberInput
          label="New goal budget"
          description={
            <>
              {`Now ${money(from)}, and the goal has spent ${money(spentOf(goal))}${goal.budget_block_at ? `; it stops at ${money(goal.budget_block_at)}` : ""}. `}
              <CeilingNote ceiling={ceiling} reached={ceiling !== null && Number(to) >= ceiling} raises={raises} />
            </>
          }
          {...dollarInput()}
          min={0}
          max={ceiling ?? undefined}
          decimalScale={2}
          value={to}
          onChange={setTo}
          w={300}
        />
        <Button loading={busy} disabled={!(Number(to) > from)} onClick={() => void raise()}>
          {GOAL.raise_budget.asks.confirm}
        </Button>
      </Group>
      {failed && <Failed failure={failed} />}
      {failed && <CeilingRefused said={failed.said} />}
    </Stack>
  );
}

// On the goal's page: a goal past its budget says so, in the planner's words, and offers Raise budget when the
// goal's served moves do.
export function BudgetAlert({ goal, onResumed }: { goal: Goal; onResumed: () => void }) {
  const alert = budgetOf(goal);
  if (!alert.says) return null;
  // A served move, drawn for whoever the server serves it (access.ts Offered). The goal's owner raises it for anyone else.
  const raise: NoticeAction = goal.moves?.includes("raise_budget") ? <Offered><ResumeBudget goalId={goal.id} goal={goal} onResumed={onResumed} size="xs" /></Offered> : { none: "elsewhere" };
  return (
    <Notice tone={BUDGET_TONES[alert.state] ?? "info"} title={alert.title} icon={<IconCoin size={18} />} mb="md" role="alert" data-testid="budget-alert" action={raise}>
      <Text size="sm">{alert.says}</Text>
    </Notice>
  );
}
