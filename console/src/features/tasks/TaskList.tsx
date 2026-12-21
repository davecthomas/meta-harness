// Created by the meta-harness in run t-e507d448f926:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { TIPS } from "../help/tips";
import { useMemo, useState, type ReactNode } from "react";
import { Anchor, Stack, Table, Text, UnstyledButton } from "@mantine/core";
import { useNavigate } from "react-router-dom";
import type { Task, TaskStage } from "../../api";
import { issueUrl } from "../../api";
import { useNow } from "../../clock";
import { useNearEnd } from "../../readPages";
import { RowCards } from "../../components/RowCards";
import { Said } from "../../components/Said";
import { DataTable, IssueLink, LabelTip, NameCell, PrLink, StatusBadge, TitleLink } from "../../components/ui";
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
  // When the row last changed, as the page gives it. Else the task's status_changed_at.
  changedAt?: string | null;
};

// The sortable columns, each with the direction its first press gives: 1 is low to high, -1 high to low.
type SortColumn = "name" | "issueState" | "status" | "pr" | "ran" | "waitsOn" | "updated";
const FIRST: Record<SortColumn, 1 | -1> = { name: 1, issueState: 1, status: 1, pr: -1, ran: -1, waitsOn: -1, updated: -1 };
const STAGES: TaskStage[] = ["queued", "running", "review", "done", "stopped"];
type Sort = { column: SortColumn; direction: 1 | -1 };

// When the row last changed: the page's time for it, else its task's status_changed_at. Null when it has neither.
export function changedOf(r: TaskRow): string | null {
  return r.changedAt || r.task?.status_changed_at || null;
}

const timeOf = (r: TaskRow): number | null => {
  const at = changedOf(r);
  const ms = at ? Date.parse(at) : NaN;
  return Number.isNaN(ms) ? null : ms;
};

// What a row holds in a column, to sort by; null when it holds nothing. Nothing here reads the clock, so a running
// task's timer never moves its row.
function valueOf(r: TaskRow, column: SortColumn): number | string | null {
  const t = r.task;
  switch (column) {
    case "name":
      return (t?.title || r.title || "").toLowerCase() || null;
    case "issueState":
      return r.issueState || null;
    case "status": {
      const stage = t?.stage ? STAGES.indexOf(t.stage) : -1;
      return stage < 0 ? null : stage;
    }
    case "pr": {
      const n = t?.pr_url?.match(/(\d+)\/?$/);
      return n ? Number(n[1]) : null;
    }
    case "ran": {
      const seconds = t?.run_seconds ?? 0;
      return seconds > 0 || t?.running_since ? seconds : null;
    }
    case "waitsOn":
      return r.dependsOn?.length || null;
    case "updated":
      return timeOf(r);
  }
}

// The rows in the order the reader asked for. A row with nothing in the column goes last either way, and rows
// that tie go newest change first.
function sortRows(rows: TaskRow[], sort: Sort): TaskRow[] {
  const keyed = rows.map((r) => ({ r, v: valueOf(r, sort.column), t: timeOf(r) ?? -Infinity, s: r.task?.status ?? "" }));
  const order = (a: number | string, b: number | string) => (a < b ? -1 : a > b ? 1 : 0);
  return keyed
    .sort((a, b) => {
      if (a.v === null || b.v === null) return a.v === b.v ? b.t - a.t || 0 : a.v === null ? 1 : -1;
      const by = order(a.v, b.v) || (sort.column === "status" ? order(a.s, b.s) : 0);
      return by * sort.direction || (b.t > a.t ? 1 : b.t < a.t ? -1 : 0);
    })
    .map((k) => k.r);
}

// The columns a page turns on. Task, Status, Pull request and Running time show in every list.
export type TaskColumns = { repo?: boolean; issueState?: boolean; why?: boolean; waitsOn?: boolean; updated?: boolean };

// A column's heading, and the column it sorts by when the page turns sorting on.
type HeadSpec = { label: string; info?: string; column?: SortColumn };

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
  // Sorting by the headings, from the newest change first. The Tasks page leaves it off and keeps its server order.
  sort?: boolean;
  // With sort: how many rows show at first, and how many more each time the reader nears the end.
  pageSize?: number;
}) {
  const navigate = useNavigate();
  const cols = props.columns ?? {};
  const [sort, setSort] = useState<Sort>({ column: "updated", direction: -1 });
  const sorted = useMemo(() => (props.sort ? sortRows(props.rows, sort) : props.rows), [props.rows, props.sort, sort]);
  const [limit, setLimit] = useState(props.pageSize ?? Infinity);
  const rows = sorted.slice(0, limit);
  const more = rows.length < sorted.length;
  const sentinel = useNearEnd(() => setLimit((w) => w + (props.pageSize ?? 0)), !!props.pageSize && more, rows.length);
  // One clock for every row, ticking only while a listed task is running.
  const now = useNow(rows.some((r) => !!r.task?.running_since));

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
      updated: changedOf(r) ? <Text size="sm" c="dimmed">{dateTimeWithZone(changedOf(r)!)}</Text> : null,
    };
  }

  const specs: HeadSpec[] = [
    { label: "Task", column: "name" },
    ...(cols.issueState ? [{ label: "Issue state", info: TIPS.issueState, column: "issueState" as const }] : []),
    { label: "Status", column: "status" },
    ...(cols.why ? [{ label: "Why it is waiting" }] : []),
    ...(cols.repo ? [{ label: "Repo" }] : []),
    { label: "Pull request", column: "pr" },
    { label: "Running time", info: TIPS.runningTime, column: "ran" },
    ...(cols.waitsOn ? [{ label: "Waits on", info: TIPS.waitsOn, column: "waitsOn" as const }] : []),
    ...(cols.updated ? [{ label: "Last updated", column: "updated" as const }] : []),
  ];
  // Pressing the sorted heading reverses it; any other heading sorts by its column in its first direction.
  const press = (column: SortColumn) =>
    setSort((s) => (s.column === column ? { column, direction: s.direction === 1 ? -1 : 1 } : { column, direction: FIRST[column] }));
  const heading = (h: HeadSpec): ReactNode => {
    if (!props.sort || !h.column) return h.info ? ([h.label, h.info] as const) : h.label;
    const column = h.column;
    const button = <UnstyledButton fw="inherit" fz="inherit" onClick={() => press(column)}>{h.label}</UnstyledButton>;
    return h.info ? <LabelTip label={button} info={h.info} named={`What ${h.label} is`} /> : button;
  };
  const head = [
    ...(props.select ? [""] : []),
    ...specs.map(heading),
    ...(props.actions ? [""] : []),
  ];
  const marks: ("ascending" | "descending" | "none" | undefined)[] | undefined = props.sort
    ? [
        ...(props.select ? [undefined] : []),
        ...specs.map((h) => (!h.column ? undefined : sort.column === h.column ? sort.direction === 1 ? "ascending" : "descending" : "none")),
      ]
    : undefined;

  return (
    <>
    <RowCards
      table={
        <DataTable head={head} sorted={marks}>
          {rows.map((r, i) => {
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
      cards={rows.map((r, i) => {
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
            ...(cols.updated ? ([["Last updated", c.updated]] as [string, ReactNode][]) : []),
          ],
          actions: actions.length ? actions : undefined,
        };
      })}
    />
    {props.pageSize ? <div ref={sentinel} /> : null}
    </>
  );
}
