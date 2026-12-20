// Created by the meta-harness in run t-e507d448f926:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { TIPS } from "../help/tips";
import type { ReactNode } from "react";
import { Anchor, Stack, Table, Text } from "@mantine/core";
import { useNavigate } from "react-router-dom";
import type { Task } from "../../api";
import { issueUrl } from "../../api";
import { useNow } from "../../clock";
import { RowCards } from "../../components/RowCards";
import { Said } from "../../components/Said";
import { DataTable, IssueLink, NameCell, PrLink, StatusBadge, TitleLink } from "../../components/ui";
import { statusOf } from "./shownStatus";
import { waitReason } from "./WaitingToStart";
import { WaitLine, drawsWaitLine } from "./WaitLine";
import { Holds, rowLevel } from "../../access";
import { dateTimeWithZone, stopwatch } from "../../display";

// One row of a list of tasks: a task, or an issue that has no task yet.
export type TaskRow = {
  key: string;
  task?: Task | null;
  // The title when the task has none to give: an issue with no task, or a task read before its own.
  title?: string;
  issueRef?: string;
  issueState?: string;
  // The status a read of the issue served for its task, which an outside system's hold shows in.
  shown?: string;
  // Why the issue was refused. It shows under the status.
  refusedReason?: string | null;
  dependsOn?: string[];
  // The note on an issue split into tasks or from one.
  note?: ReactNode;
  // An issue that was split has no task of its own, and says so in its note, not as "No task".
  wasSplit?: boolean;
  // For an issue with no task: opens the panel in Muxxy that says what its box opens (goals/IssueOpens.tsx).
  opens?: { label: string; open: () => void };
  testId?: string;
};

// The columns a page turns on. Task, Status, Pull request and Running time show in every list.
export type TaskColumns = { repo?: boolean; issueState?: boolean; why?: boolean; waitsOn?: boolean; updated?: boolean };

// The time a task has run: its finished runs plus the run going now. A dash when it never ran.
export function runningTime(t: { run_seconds?: number; running_since?: string | null }, now: number): string {
  const since = t.running_since ? Date.parse(t.running_since) : NaN;
  const live = Number.isNaN(since) ? 0 : Math.max(0, now - since) / 1000;
  const total = (t.run_seconds ?? 0) + live;
  return total > 0 || !Number.isNaN(since) ? stopwatch(total * 1000) : "–";
}

const isRunning = (t?: Task | null) => !!t?.running_since;

// A slot's controls read the reader's level for the row's task (access.ts Holds), so a task they may only read is
// drawn none. A row with no task keeps the page's level, such as its goal's.
const held = (r: TaskRow, node: ReactNode): ReactNode => (r.task && node ? <Holds level={rowLevel(r.task)}>{node}</Holds> : node);

// Every list of tasks in the console, drawn once: a column added here shows on every page. A page picks the
// optional columns and fills the two slots: select, a leading cell (clearing), and actions, a trailing one.
export function TaskList(props: {
  rows: TaskRow[];
  needed?: ReadonlySet<string>;
  columns?: TaskColumns;
  select?: (row: TaskRow) => ReactNode;
  actions?: (row: TaskRow) => ReactNode;
  // More under a task's status: a review verdict, a line on what it waits for.
  statusExtra?: (row: TaskRow) => ReactNode;
  // The row the keyboard has picked.
  picked?: number;
}) {
  const navigate = useNavigate();
  const cols = props.columns ?? {};
  // One clock for every row, ticking only while a listed task is running.
  const now = useNow(props.rows.some((r) => !!r.task?.running_since));

  // A row with a task opens it: a click, Enter, or Ctrl- or Cmd-click for a new tab, as a link does.
  const to = (r: TaskRow) => (r.task ? `/tasks/${r.task.id}` : null);
  const open = (r: TaskRow, newTab: boolean) => {
    const path = to(r);
    if (!path) return;
    if (newTab) window.open(path, "_blank", "noopener");
    else navigate(path);
  };
  // A link, button or box in a row does its own work.
  const own = (target: EventTarget) => target instanceof Element && !!target.closest("a,button,input,label");

  function cells(r: TaskRow) {
    const t = r.task;
    const title = t?.title || r.title;
    const noTask = !t && !r.wasSplit;
    const status = t ? statusOf({ ...t, shown: r.shown ?? t.shown }, props.needed) : (r.shown ?? (r.refusedReason ? "refused" : null));
    return {
      name: (
        <>
          {t ? (
            <TitleLink to={`/tasks/${t.id}`} title={title ?? ""} id={t.id} name={t.name} />
          ) : r.opens ? (
            <Anchor component="button" type="button" ta="left" fw={500} size="sm" aria-label={r.opens.label} onClick={r.opens.open}>{title || r.issueRef}</Anchor>
          ) : title ? (
            !t && r.issueRef && issueUrl(r.issueRef) ? (
              <Anchor href={issueUrl(r.issueRef)!} target="_blank" fw={500} size="sm">{title}</Anchor>
            ) : (
              <Text fw={500} size="sm">{title}</Text>
            )
          ) : null}
          {noTask && <Text size="sm" c="dimmed">No task</Text>}
          {/* The issue key has a line of its own, under a title that is a link or not. A planner task has none. */}
          {r.issueRef && t?.task_type !== "plan" && <div><IssueLink issueRef={r.issueRef} /></div>}
          {r.note}
        </>
      ),
      status: (
        <>
          {status && <StatusBadge status={status} />}
          {props.statusExtra?.(r)}
          {r.refusedReason && <Text size="sm" c="dimmed" mt={4} component="div"><Said raw={r.refusedReason} /></Text>}
        </>
      ),
      waits: t ? drawsWaitLine(t) ? <WaitLine task={t} /> : <Text size="sm">{waitReason(t)}</Text> : null,
      repo: t ? <Text ff="monospace" size="xs">{t.repo}</Text> : null,
      issueState: <Text size="sm">{r.issueState}</Text>,
      pr: t?.pr_url ? <PrLink url={t.pr_url} /> : null,
      ran: t ? <Text size="sm">{runningTime(t, now)}</Text> : null,
      waitsOn: <Stack gap={2}>{(r.dependsOn ?? []).map((d) => <IssueLink key={d} issueRef={d} />)}</Stack>,
      updated: t ? <Text size="sm" c="dimmed">{dateTimeWithZone(t.updated_at)}</Text> : null,
    };
  }

  const head = [
    ...(props.select ? [""] : []),
    "Task",
    ...(cols.issueState ? [["Issue state", TIPS.issueState]] : []),
    "Status",
    ...(cols.why ? ["Why it is waiting"] : []),
    ...(cols.repo ? ["Repo"] : []),
    "Pull request",
    ["Running time", TIPS.runningTime],
    ...(cols.waitsOn ? [["Waits on", TIPS.waitsOn]] : []),
    ...(cols.updated ? ["Updated"] : []),
    ...(props.actions ? [""] : []),
  ];

  return (
    <RowCards
      table={
        <DataTable head={head}>
          {props.rows.map((r, i) => {
            const c = cells(r);
            const path = to(r);
            const panel = !path ? r.opens : undefined;
            return (
              <Table.Tr
                key={r.key}
                data-testid={r.testId}
                data-picked={props.picked === i || undefined}
                role={path ? "link" : undefined}
                tabIndex={path ? 0 : undefined}
                aria-label={path ? `Open task ${r.task?.title ?? r.task?.id}` : undefined}
                bg={props.picked === i ? "var(--mantine-color-default-hover)" : undefined}
                onClick={path ? (e) => !own(e.target) && open(r, e.ctrlKey || e.metaKey) : panel ? (e) => !own(e.target) && panel.open() : undefined}
                onKeyDown={path ? (e) => e.key === "Enter" && !own(e.target) && open(r, e.ctrlKey || e.metaKey) : undefined}
                style={{
                  cursor: path || panel ? "pointer" : "default",
                  boxShadow: isRunning(r.task) ? "inset 3px 0 0 var(--mantine-color-teal-6)" : undefined,
                }}
              >
                {props.select && <Table.Td w={36}>{held(r, props.select(r))}</Table.Td>}
                <NameCell>{c.name}</NameCell>
                {cols.issueState && <Table.Td>{c.issueState}</Table.Td>}
                <Table.Td maw={320}>{c.status}</Table.Td>
                {cols.why && <Table.Td maw={360}>{c.waits}</Table.Td>}
                {cols.repo && <Table.Td>{c.repo}</Table.Td>}
                <Table.Td>{c.pr}</Table.Td>
                <Table.Td>{c.ran}</Table.Td>
                {cols.waitsOn && <Table.Td data-testid="waits-on">{c.waitsOn}</Table.Td>}
                {cols.updated && <Table.Td>{c.updated}</Table.Td>}
                {props.actions && <Table.Td>{held(r, props.actions(r))}</Table.Td>}
              </Table.Tr>
            );
          })}
        </DataTable>
      }
      cards={props.rows.map((r, i) => {
        const c = cells(r);
        const actions = [props.select?.(r), props.actions?.(r)].filter(Boolean).map((node) => held(r, node));
        return {
          key: r.key,
          name: c.name,
          picked: props.picked === i,
          fields: [
            ...(cols.issueState ? ([["Issue state", c.issueState]] as [string, ReactNode][]) : []),
            ["Status", c.status],
            ...(cols.why ? ([["Why it is waiting", c.waits]] as [string, ReactNode][]) : []),
            ...(cols.repo ? ([["Repo", c.repo]] as [string, ReactNode][]) : []),
            ["Pull request", c.pr],
            ["Running time", c.ran],
            ...(cols.waitsOn ? ([["Waits on", c.waitsOn]] as [string, ReactNode][]) : []),
            ...(cols.updated ? ([["Updated", c.updated]] as [string, ReactNode][]) : []),
          ],
          actions: actions.length ? actions : undefined,
        };
      })}
    />
  );
}
