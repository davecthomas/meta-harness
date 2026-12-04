import { say, sayInline } from "../../said";
import { useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { Anchor, Button, Group, Stack, Text } from "@mantine/core";
import { IconArrowBackUp, IconExternalLink, IconGitMerge, IconRefresh, IconX } from "@tabler/icons-react";
import { api, type Task, type TaskStanding } from "../../api";
import { ConfirmButton } from "../../components/ConfirmButton";
import { afterFailedChange } from "../../client";
import { VoicePanel } from "../../components/Voice";
import { when } from "../../components/ui";
import { usd } from "../../money";
import { retryLimit } from "./Remedies";
import { heldBy, WaitsOnOutside } from "../../components/Outside";
import { stepOwner } from "./owners";
import { Said, SaidDetails } from "../../components/Said";

// The Task Manager, at the head of a task's page: who has the task, what the Task Manager saw, and for a task
// that waits on a person, the moves it offers as buttons. The moves and their order are the supervisor's
// (supervisor/moves.py), worked out from how the pull request really stands. The first is the recommended one.


// What the Task Manager says first, by who has the task.
const OPENING: Record<TaskStanding["owner"], string> = {
  operator: "I need you on this one.",
  supervisor: "I have this one.",
  workflow: "Nothing for you to do: the task is running.",
  scheduler: "Nothing for you to do: the task is waiting its turn.",
  planner: "Nothing for you to do: the Goal Planner has it.",
  // Said with the system's name, by WaitsOnOutside.
  outside: "",
};

// A task nobody has: it was canceled, or its goal was. Its record names the planner, whose sweep closes what
// is left of a goal, and saying the Goal Planner "has it" would read as work still going on.
const OVER = "Nothing for you to do: this task is over.";
// A task its goal goes on without (the supervisor's rules.SET_ASIDE). It keeps its moves.
const SET_ASIDE = "I set this one aside. The goal goes on without it.";

interface Move {
  label: string;
  icon?: ReactNode;
  // Asked before the move runs: the dialog's title and what will happen.
  asks?: { title: string; says: string };
  run?: (task: Task) => Promise<unknown>;
  // A move that opens a page instead of doing something here.
  to?: (task: Task) => { href: string; outside?: boolean } | null;
}

// The moves a person is offered for this task, best first, as the server serves them (moves.served): the ones
// the supervisor ranked for a task it handed to a person or set aside, and what a person may always do. A step
// Muxxy takes itself is not among them, and work an outside system holds has none. Every page that draws a
// button for a task's move reads them here.
export function offeredMoves(task: Pick<Task, "standing">): string[] {
  if (heldBy(task)) return [];
  return task.standing?.moves ?? [];
}

// Whether this task's served moves offer the move: what a panel with its own form asks before it shows.
export function offers(task: Pick<Task, "standing">, move: string): boolean {
  return offeredMoves(task).includes(move);
}

function movesFor(task: Task): Record<string, Move> {
  const limit = usd(retryLimit(task, false));
  return {
    merge: {
      label: "Merge",
      icon: <IconGitMerge size={14} />,
      asks: { title: "Merge the pull request?", says: "The review passed. The pull request merges once its checks pass on the latest code of the branch it merges into." },
      run: (t) => api.mergeTask(t.id),
    },
    resolve_and_merge: {
      label: "Resolve the conflict and merge",
      icon: <IconGitMerge size={14} />,
      asks: {
        title: "Resolve the conflict and merge?",
        says: `Muxxy first runs a fix to resolve the conflict with the branch the pull request merges into. Then it runs the checks and a new review, and the pull request merges once that review is clean. The task can spend up to ${limit}.`,
      },
      run: (t) => api.mergeTask(t.id),
    },
    retry_stronger: { label: "Retry with a stronger model", icon: <IconArrowBackUp size={14} />, run: (t) => api.retryTask(t.id, retryLimit(t, false), true) },
    retry: { label: "Retry", icon: <IconArrowBackUp size={14} />, run: (t) => api.retryTask(t.id, retryLimit(t, false)) },
    merge_as_is: {
      label: "Merge as it is",
      icon: <IconGitMerge size={14} />,
      asks: { title: "Merge as it is?", says: "The last review's findings stay unfixed, and the pull request merges once its checks pass." },
      run: (t) => api.mergeTask(t.id),
    },
    start_over: {
      label: "Start over on main",
      icon: <IconArrowBackUp size={14} />,
      asks: {
        title: "Start over on main?",
        says: `This closes the pull request and deletes its branch. The task then starts again from the latest code and opens a new pull request. It can spend up to ${limit}.`,
      },
      run: (t) => api.restartTask(t.id, retryLimit(t, false)),
    },
    cancel: {
      label: "Cancel the task",
      icon: <IconX size={14} />,
      asks: { title: "Cancel the task?", says: "The task ends and no more runs start for it. Its pull request stays open on GitHub." },
      run: (t) => api.cancelTask(t.id),
    },
    open_pull_request: {
      label: "Open the pull request",
      icon: <IconExternalLink size={14} />,
      to: (t) => (t.pr_url && /^https?:/.test(t.pr_url) ? { href: t.pr_url, outside: true } : null),
    },
    open_goal: { label: "Open the goal", to: (t) => (t.goal_id ? { href: `/goals/${t.goal_id}` } : null) },
    restart_checks: {
      label: "Restart the checks",
      icon: <IconRefresh size={14} />,
      asks: { title: "Restart the checks?", says: "Muxxy closes the pull request and opens it again, so GitHub starts its checks from nothing. The pull request merges once they pass." },
      run: (t) => api.restartChecks(t.id),
    },
    // What only the person's own account settles: each opens Settings at its section.
    reconnect_github: { label: "Reconnect GitHub", to: () => ({ href: "/settings#github" }) },
    add_model_key: { label: "Add a model key", to: () => ({ href: "/settings#model-keys" }) },
    install_app: { label: "Install the GitHub App", to: () => ({ href: "/settings#github" }) },
  };
}

// The served moves this panel has a button for, the recommended one (standing.recommended) filled and marked.
// A move with a form of its own on the task's page (a budget hold, a review, a workflow change) is drawn there.
export function TaskMoves({ task, moves, onChanged }: { task: Task; moves: string[]; onChanged?: () => void }) {
  const [busy, setBusy] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const known = movesFor(task);
  const offered = moves.filter((id) => known[id] && (!known[id].to || known[id].to!(task)));
  if (!offered.length) return null;

  async function go(id: string) {
    setBusy(id);
    setError(null);
    try {
      await known[id].run!(task);
      setDone(id);
    } catch (err) {
      const after = afterFailedChange(err);
      setError(
        `${known[id].label} did not go through: ${err instanceof Error ? err.message : String(err)}. ` +
          (after === "Nothing changed." ? "Nothing changed. Try it again." : after),
      );
      throw err;
    } finally {
      setBusy(null);
      onChanged?.();
    }
  }

  const spends = offered.some((id) => id === "retry" || id === "retry_stronger");
  return (
    <Stack gap={6} mt="xs">
      <Group gap="sm" data-testid="task-manager-moves">
        {offered.map((id) => {
          const move = known[id];
          const first = id === task.standing?.recommended;
          const label = `${move.label}${first ? " (recommended)" : ""}`;
          const variant = first ? "filled" : "default";
          const to = move.to?.(task);
          if (to) {
            return to.outside
              ? <Button key={id} component="a" href={to.href} target="_blank" rel="noreferrer" size="compact-sm" variant={variant} leftSection={move.icon}>{label}</Button>
              : <Button key={id} component={Link} to={to.href} size="compact-sm" variant={variant} leftSection={move.icon}>{label}</Button>;
          }
          if (move.asks) {
            return (
              <ConfirmButton
                key={id}
                size="compact-sm"
                variant={variant}
                color={id === "cancel" ? "red" : undefined}
                loading={busy === id}
                disabled={!!done}
                leftSection={move.icon}
                label={done === id ? "Requested" : label}
                title={move.asks.title}
                says={move.asks.says}
                confirm={move.label}
                onConfirm={() => go(id)}
              />
            );
          }
          return (
            <Button key={id} size="compact-sm" variant={variant} loading={busy === id} disabled={!!done} leftSection={move.icon} onClick={() => void go(id).catch(() => undefined)}>
              {done === id ? "Sent back to the queue" : label}
            </Button>
          );
        })}
      </Group>
      {spends && !done && <Text size="xs" c="dimmed">A retry can spend up to {usd(retryLimit(task, false))}.</Text>}
      {error && <Text size="xs" c="red">{error}</Text>}
    </Stack>
  );
}

export function TaskManagerPanel({ task, status, children, onChanged }: {
  task: Task;
  status: string;
  // What the task's failure says in full, shown under the Task Manager's words.
  children?: ReactNode;
  onChanged?: () => void;
}) {
  const standing = task.standing;
  if (!standing || status === "closed") return children ? <>{children}</> : null;
  // An outside system has it: said calmly, with the reason as served, and no button.
  const system = heldBy(task);
  if (system) {
    return (
      <VoicePanel who="manager" note={`last checked ${when(standing.checked_at)}`} testId="task-manager-panel">
        <WaitsOnOutside system={system} size="lg" />
        <Text size="sm" mt={2} data-owner={stepOwner(task)}><Said served={standing.said} raw={standing.reason} inline /></Text>
        <SaidDetails served={standing.said} raw={standing.reason} />
      </VoicePanel>
    );
  }
  const mine = standing.owner === "supervisor";
  const yours = standing.owner === "operator";
  const aside = standing.situation === "set_aside";
  const moves = offeredMoves(task);
  return (
    <VoicePanel who="manager" note={`last checked ${when(standing.checked_at)}`} testId="task-manager-panel">
      <Text fw={650} size={yours || mine ? "lg" : "sm"} lh={1.3} data-owner={stepOwner(task)}>{standing.over ? OVER : aside ? SET_ASIDE : OPENING[standing.owner] ?? ""}</Text>
      <Text size="sm" mt={2}>
        {standing.owner === "workflow" && task.status_reason ? <Said served={task.said} raw={task.status_reason} inline /> : <Said served={standing.said} raw={standing.reason} inline />}
        {standing.saw ? ` ${say(standing.saw)}` : ""}
        {mine && standing.attempts > 0 && ` I have acted on it ${standing.attempts} ${standing.attempts === 1 ? "time" : "times"}.`}
        {mine && " I will check again within a minute."}
        {mine && standing.last_error && ` My last try failed${sayInline(standing.last_error) ? `: ${sayInline(standing.last_error)}` : ""}. I'll try again.`}
      </Text>
      {standing.owner === "workflow" && task.status_reason ? <SaidDetails served={task.said} raw={task.status_reason} /> : <SaidDetails served={standing.said} raw={standing.reason} />}
      {yours && !standing.recommended && standing.ask && <Text size="sm" mt={2}><Text span fw={600}>What to do:</Text> {say(standing.ask)}</Text>}
      {standing.recommended && <TaskMoves task={task} moves={moves} onChanged={onChanged} />}
      {(yours || mine) && <Text size="xs" c="dimmed" mt={6}>It has been this way since {when(standing.since)}. <Anchor component={Link} to="/help#stuck-tasks" size="xs">How I decide</Anchor></Text>}
      {children && <div style={{ marginTop: 12 }}>{children}</div>}
    </VoicePanel>
  );
}
