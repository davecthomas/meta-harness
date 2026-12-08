// Created by the meta-harness in run t-0dc1dc0e11de:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { statusOf, useNeededTasks } from "../../tasks/shownStatus";
import { withTasks } from "../issueTasks";
import { type ReactNode, useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { Alert, Anchor, Badge, Button, Group, SegmentedControl, Stack, Table, Text } from "@mantine/core";
import { reloadNeeds, useNeedsYou } from "../../overview/needsYou";
import { Said } from "../../../components/Said";
import { UnstickGoal } from "../Unstick";
import { GoalBoard, GoalGraph, GoalProgress, needOf } from "../GoalBoard";
import { NeedButton } from "../needActions";
import { heldBy, useOutside } from "../../../components/Outside";
import { holderLabel, isSystemHolder } from "../holder";
import { GoalFailures } from "../GoalFailures";
import { NotReadyIssues } from "../NotReady";
import { SetAsideIssues } from "../SetAside";
import { HeldActions } from "../sizing";
import { RemoveIssue } from "../RemoveIssue";
import { UndoSplit, UndoSplits } from "../UndoSplit";
import { SplitNote } from "../SplitNote";
import { originals } from "../splits";
import { issueUrl, trackerTitle } from "../../../api";
import { DataTable, Empty, IssueLink, PrLink, ScrollFold, SectionTitle, StatusBadge, when } from "../../../components/ui";
import { useInfinite } from "../../../hooks";
import { useNow } from "../../../clock";
import type { GoalTabProps } from "./types";

// When the board last refreshed, counted up each second, or why its latest refresh failed.
function Refreshed({ at, error }: { at: number | null; error: string | null }) {
  const now = useNow();
  // While an outside system is down a failed refresh is no alarm: the board keeps what it shows.
  const down = useOutside();
  if (error) return <Text size="xs" c={down.length ? "dimmed" : "red"} data-testid="refreshed">not refreshed: {error}</Text>;
  if (at === null) return null;
  const seconds = Math.max(0, Math.round((now - at) / 1000));
  return <Text size="xs" c="dimmed" data-testid="refreshed">updated {seconds < 2 ? "just now" : `${seconds} seconds ago`}</Text>;
}

// The goal's issues in a box that scrolls and folds once there are some; an empty goal's one line needs no box.
// split: how many of them were split into tasks, which the progress above counts in their place.
function ListBox({ count, split, children }: { count: number; split: number; children: ReactNode }) {
  return <ScrollFold count={count} what={`the ${count} issues${split ? ` (${split} split into tasks)` : ""}`}>{children}</ScrollFold>;
}

// The goal's work: what is stuck, failed or set aside, how far it has come, and its issues as a board, graph or table.
export function WorkTab(props: GoalTabProps) {
  const { goal, tasks, open, status, spend, taskSteps, waiting, states, refreshed, refreshError, reload, showSpend } = props;
  const navigate = useNavigate();
  const needed = useNeededTasks();
  // Every row with its task, so the board, the graph and the table open the task, not the tracker.
  const progress = useMemo(() => withTasks(props.progress, tasks), [props.progress, tasks]);
  // The goal's needs, from the one list every page reads: what puts an issue in Needs attention.
  const { items: needItems, error: needsError } = useNeedsYou();
  const goalNeeds = useMemo(() => (needItems ?? []).filter((i) => i.need.goal_id === goal.id).map((i) => i.need), [needItems, goal.id]);
  const [view, setView] = useState<"board" | "graph" | "table" | null>(null);
  // An active goal opens on its board; any other on the table, until the operator picks a view.
  const shownView = view ?? (goal.status === "active" ? "board" : "table");
  // The issues the goal works on: one that is not ready is listed apart, and is not counted as left to do.
  const working = useMemo(() => (progress ?? []).filter((i) => !i.waits_for_status && !i.set_aside), [progress]);
  // What each issue is called and was split into or from, for the table, whose rows hold neither.
  const byRef = useMemo(() => new Map((progress ?? []).map((i) => [i.ref, i])), [progress]);
  const splitFrom = useMemo(() => originals(progress ?? []), [progress]);
  // A goal's issues are all in one response; the table reads ahead through them 50 at a time.
  const issues = useMemo(() => withTasks(goal.issues ?? [], tasks) ?? [], [goal, tasks]);
  const shown = useInfinite(
    async (offset, limit) => ({ items: issues.slice(offset, offset + limit), total: issues.length }),
    50,
    `${goal.id}:${issues.length}`,
  );
  return (
    <>
      {waiting && (
        <>
          <SectionTitle>Open issues with this goal's label</SectionTitle>
          <Text size="sm" c="dimmed" mb="sm">
            These are not part of the goal yet. When you press Start, each one becomes a task, unless another goal already has it.
          </Text>
          {waiting.length ? (
            <DataTable head={["Issue", "Title", "Updated", "Already in goal"]}>
              {waiting.map((i) => (
                <Table.Tr key={i.ref}>
                  <Table.Td><IssueLink issueRef={i.ref} /></Table.Td>
                  <Table.Td><Text size="sm">{i.title}</Text></Table.Td>
                  <Table.Td><Text size="sm" c="dimmed">{when(i.updated_at)}</Text></Table.Td>
                  <Table.Td>
                    {i.held_by && (isSystemHolder(i.held_by)
                      ? <Text size="xs">{holderLabel(i.held_by)}</Text>
                      : <Anchor component={Link} to={`/goals/${i.held_by}`} ff="monospace" size="xs">{i.held_by}</Anchor>)}
                  </Table.Td>
                </Table.Tr>
              ))}
            </DataTable>
          ) : (
            <Empty>
              No open issue has the label <Badge variant="outline" tt="none" radius="sm">{goal.label}</Badge> in the goal's repos yet. Add the label to an issue, or pick issues with Add issues.
            </Empty>
          )}
        </>
      )}

      <div id="goal-issues" />
      {/* A goal that only planned: its tasks are written and wait for Build this plan (planner/actions.py). */}
      {goalNeeds.filter((need) => need.action === "build_plan").map((need) => (
        <Alert key={need.action} color="cyan" variant="light" mb="md" data-testid="build-plan">
          <Stack gap="xs" align="flex-start">
            <Text size="sm">{need.what}</Text>
            <NeedButton need={need} planning={false} goalId={goal.id} label={goal.label ?? null} onDone={() => { void reloadNeeds(); reload(); }} />
          </Stack>
        </Alert>
      ))}
      <SectionTitle
        right={
          issues.length > 0 && (
            <Group gap="md">
            {states && (
              <Text size="xs" c="dimmed" data-testid="states-checked">
                {states.complete ? "issue states read from " + trackerTitle(goal.tracker ?? "github") : "some issue states could not be read from " + trackerTitle(goal.tracker ?? "github") + "; last tried"} {when(states.at)}
              </Text>
            )}
            <Refreshed at={refreshed} error={refreshError} />
            <SegmentedControl
              size="xs"
              value={shownView}
              onChange={(v) => setView(v as "board" | "graph" | "table")}
              data={[{ value: "board", label: "Board" }, { value: "graph", label: "Graph" }, { value: "table", label: "Table" }]}
            />
            </Group>
          )
        }
      >
        Issues and tasks
      </SectionTitle>
      {needsError && (
        <Alert color="yellow" title="What needs you could not be read" mb="sm">
          <Group gap="sm"><Text size="sm">{`Until Muxxy can read that list, no issue shows under Needs attention: ${needsError}`}</Text><Button size="xs" variant="default" onClick={() => void reloadNeeds()}>Try again</Button></Group>
        </Alert>
      )}
      {open && !heldBy(goal) && <UnstickGoal goalId={goal.id} watch={Object.values(tasks).map((t) => `${t.id}:${t.status}:${t.waiting_on ?? ""}`).join(",")} onChanged={() => reload()} />}
      {progress && <GoalFailures issues={progress} tasks={tasks} need={needOf(goalNeeds)} ended={!open} onChanged={() => reload()} />}
      {progress && <NotReadyIssues goalId={goal.id} issues={progress} readOnly={!open} onChanged={() => reload()} />}
      {working.length > 0 && <GoalProgress issues={working} all={progress ?? undefined} spend={spend} budget={goal.max_usd} goal={goal} onSpend={() => showSpend()} />}
      <ListBox count={issues.length} split={(progress ?? []).filter((i) => i.split_in_place).length}>
      {issues.length > 0 && progress && shownView === "board" ? (
        <GoalBoard
          issues={working}
          all={progress}
          tasks={tasks}
          spend={spend}
          steps={taskSteps}
          goalId={open ? goal.id : undefined}
          onFixed={() => reload()}
          needs={goalNeeds}
          goalPaused={goal.status === "paused"}
          onNeedDone={() => {
            void reloadNeeds();
            reload();
          }}
          actions={(i) => (
            <>
              <HeldActions goalId={goal.id} label={goal.label} issue={i} readOnly={!open} onChanged={() => reload()} />
              {open && <UndoSplit goalId={goal.id} issue={i} onChanged={() => reload()} />}
            </>
          )}
        />
      ) : issues.length > 0 && progress && shownView === "graph" ? (
        <>
          <GoalGraph issues={working} all={progress} tasks={tasks} ended={!open} needs={goalNeeds} onNeedDone={() => {
            void reloadNeeds();
            reload();
          }} />
          {open && <UndoSplits goalId={goal.id} issues={working} onChanged={() => reload()} />}
        </>
      ) : issues.length ? (
        <DataTable head={["Task", "Issue state", "Task status", "Pull request", "Waits on", ""]}>
          {shown.items.map((i) => {
            const task = i.task_id ? tasks[i.task_id] : undefined;
            const read = byRef.get(i.ref);
            const to = i.task_id ? `/tasks/${i.task_id}` : null;
            // The task's title, else the progress read's, else the label queue's, which has it before progress loads.
            const title = task?.title || read?.title || waiting?.find((w) => w.ref === i.ref)?.title;
            // A row with a task opens it: a click, Enter, or Ctrl- or Cmd-click for a new tab, as a link does.
            const open = (newTab: boolean) => {
              if (!to) return;
              if (newTab) window.open(to, "_blank", "noopener");
              else navigate(to);
            };
            const running = task?.status === "running" || task?.status === "taken_over";
            return (
              <Table.Tr
                key={i.ref}
                data-testid={`issue-row-${i.ref}`}
                role={to ? "link" : undefined}
                tabIndex={to ? 0 : undefined}
                aria-label={to ? `Open task ${task?.title ?? i.task_id}` : undefined}
                onClick={to ? (e) => open(e.ctrlKey || e.metaKey) : undefined}
                onKeyDown={to ? (e) => e.key === "Enter" && open(e.ctrlKey || e.metaKey) : undefined}
                style={{
                  cursor: to ? "pointer" : "default",
                  boxShadow: running ? "inset 3px 0 0 var(--mantine-color-teal-6)" : undefined,
                }}
              >
                <Table.Td maw={420}>
                  {title ? (
                    !to && issueUrl(i.ref) ? (
                      <Anchor href={issueUrl(i.ref)!} target="_blank" fw={500} size="sm" onClick={(e) => e.stopPropagation()}>{title}</Anchor>
                    ) : (
                      <Text fw={500} size="sm">{title}</Text>
                    )
                  ) : null}
                  {!i.task_id && !read?.was_split && <Text size="sm" c="dimmed">No task</Text>}
                  {/* The issue link opens GitHub, not the task. */}
                  <span role="presentation" onClick={(e) => e.stopPropagation()} onKeyDown={(e) => e.stopPropagation()}><IssueLink issueRef={i.ref} /></span>
                  {read && <SplitNote issue={read} from={splitFrom.get(i.ref)} />}
                </Table.Td>
                <Table.Td><Text size="sm">{i.state}</Text></Table.Td>
                <Table.Td>
                  {/* A task an outside system holds says that, whatever its own status (components/Outside.tsx). */}
                  {read?.shown ? <StatusBadge status={read.shown} /> : task ? <StatusBadge status={statusOf(task, needed)} /> : i.refused_reason && <StatusBadge status="refused" />}
                  {i.refused_reason && <Text size="sm" c="dimmed" mt={4} component="div"><Said raw={i.refused_reason} /></Text>}
                </Table.Td>
                <Table.Td onClick={(e) => e.stopPropagation()}>
                  {task?.pr_url && <PrLink url={task.pr_url} />}
                </Table.Td>
                {/* Each issue it waits on, as a link to it in its tracker: it opens there, not the task. */}
                <Table.Td onClick={(e) => e.stopPropagation()} data-testid="waits-on">
                  <Stack gap={2}>{i.depends_on.map((d) => <IssueLink key={d} issueRef={d} />)}</Stack>
                </Table.Td>
                <Table.Td>
                  {!goal.ended && read && <UndoSplit goalId={goal.id} issue={read} onChanged={() => reload()} />}
                  {!goal.ended && <RemoveIssue goalId={goal.id} issueRef={i.ref} effect={byRef.get(i.ref)?.remove_effect} onRemoved={() => reload()} />}
                </Table.Td>
              </Table.Tr>
            );
          })}
        </DataTable>
      ) : status === "not_started" ? (
        <Empty>No tasks yet. They appear when the goal starts.</Empty>
      ) : goal.status === "planning" ? (
        // What comes once the plan is approved, as the planner says it (said.awaited): who approves it, and whether
        // approving builds anything.
        <Empty>{goal.awaited ? <Said served={goal.awaited.tasks} /> : "Muxxy is planning this goal."}</Empty>
      ) : goal.ended ? (
        <Empty>The goal ended before it had any tasks.</Empty>
      ) : goal.tracker === "mh" ? (
        <Empty>{goal.awaited ? <Said served={goal.awaited.tasks} /> : "No tasks yet."}</Empty>
      ) : (
        <Empty>
          No issues yet. {goal.label ? <>Label an open issue <Badge variant="outline" tt="none" radius="sm">{goal.label}</Badge> in one of the goal's repos, or pick issues with Add issues.</> : "Pick issues with Add issues."} {goal.awaited && <Said served={goal.awaited.issues} />}
        </Empty>
      )}
      </ListBox>
      <div ref={shown.sentinel} />
      {/* What the goal goes on without, below the issues: they matter more. */}
      {progress && <SetAsideIssues goalId={goal.id} issues={progress} ended={!open} onChanged={() => reload()} />}
    </>
  );
}
