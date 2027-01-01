// Created by the meta-harness in run t-e507d448f926:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { TIPS } from "../help/tips";
import { useMemo, useState, type ReactNode } from "react";
import { Anchor, Stack, Text } from "@mantine/core";
import { Link, useNavigate } from "react-router-dom";
import type { Task, TaskStage } from "../../api";
import { issueUrl } from "../../api";
import { useNow } from "../../clock";
import { useNearEnd } from "../../readPages";
import { ColumnTable, type Column, type ColumnSort } from "../../components/ColumnTable";
import { sortRows, useSort } from "../../components/sort";
import { Said } from "../../components/Said";
import { IssueLink, PrLink, StatusBadge, TitleLink } from "../../components/ui";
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
  // The page an issue's row opens, as the planner serves it (goals/IssueOpens.tsx opensTask): an issue in planning has
  // one and no task. Without it, a row opens its task's.
  to?: string | null;
  // For an issue that opens no page: opens the panel in Muxxy that says why (goals/IssueOpens.tsx).
  opens?: { label: string; open: () => void };
  testId?: string;
  // When the row last changed, as the page gives it. Else the task's status_changed_at.
  changedAt?: string | null;
  // Who owns its goal, by name.
  owner?: string | null;
  // Since when it is in the task sandbox the row is for.
  sandboxSince?: string | null;
};

const STAGES: TaskStage[] = ["queued", "running", "review", "done", "stopped"];
const FIRST: Record<SortColumn, 1 | -1> = { name: 1, issueState: 1, status: 1, repo: 1, why: 1, pr: -1, ran: -1, waitsOn: -1, updated: -1 };
const COLUMNS = ["name", "issueState", "status", "why", "repo", "pr", "ran", "waitsOn", "updated"] as const;
type SortColumn = (typeof COLUMNS)[number];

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
      // The stage first, then the task's own status, so tasks in one stage group by status.
      const stage = t?.stage ? STAGES.indexOf(t.stage) : -1;
      return stage < 0 ? null : `${stage}${t?.status ?? ""}`;
    }
    case "repo":
      return t?.repo || null;
    case "why":
      return t ? waitReason(t) : null;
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

// The columns a page turns on. Task, Status, Pull request and Running time show in every list.
export type TaskColumns = { repo?: boolean; issueState?: boolean; why?: boolean; owner?: boolean; inSandbox?: boolean; waitsOn?: boolean; updated?: boolean };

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
  // The row the keyboard has picked, or the one a page lights up.
  picked?: number;
  // Told the row the pointer or the keyboard is on, and null once it leaves.
  onPoint?: (row: TaskRow | null) => void;
  // Sorting by the headings, from the newest change first. True sorts the rows given, in the list. A sort state
  // (from useSort) only draws the headings and the marks: the page's server orders the rows, and the list keeps
  // the order it is given.
  sort?: boolean | ColumnSort;
  // With sort: how many rows show at first, and how many more each time the reader nears the end.
  pageSize?: number;
}) {
  const navigate = useNavigate();
  const cols = props.columns ?? {};
  const point = props.onPoint;
  const mine = useSort(COLUMNS, { column: "updated", direction: -1 });
  const sort = typeof props.sort === "object" ? props.sort : mine;
  const clientSort = props.sort === true;
  // Rows that tie keep the newest change first: the sort leaves ties in the order given.
  const newestFirst = useMemo(() => [...props.rows].sort((a, b) => (timeOf(b) ?? -Infinity) - (timeOf(a) ?? -Infinity) || 0), [props.rows]);
  const sorted = useMemo(
    () => (clientSort ? sortRows(newestFirst, (r) => valueOf(r, sort.column as SortColumn), sort.direction) : props.rows),
    [props.rows, clientSort, newestFirst, sort.column, sort.direction],
  );
  const [limit, setLimit] = useState(props.pageSize ?? Infinity);
  const rows = sorted.slice(0, limit);
  const more = rows.length < sorted.length;
  const sentinel = useNearEnd(() => setLimit((w) => w + (props.pageSize ?? 0)), !!props.pageSize && more, rows.length);
  // One clock for every row, ticking only while a listed task is running or a row counts its time in a task sandbox.
  const now = useNow(rows.some((r) => !!r.task?.running_since || (!!cols.inSandbox && !!r.sandboxSince)));

  // A row with a page opens it: a click, Enter, or Ctrl- or Cmd-click for a new tab, as a link does.
  const to = (r: TaskRow) => r.to ?? (r.task ? `/tasks/${r.task.id}` : null);
  const open = (r: TaskRow, newTab: boolean) => {
    const path = to(r);
    if (!path) return;
    if (newTab) window.open(path, "_blank", "noopener");
    else navigate(path);
  };
  // A link, button or box in a row does its own work.
  const own = (target: EventTarget) => target instanceof Element && !!target.closest("a,button,input,label");

  const memo = new Map<TaskRow, ReturnType<typeof cellsOf>>();
  const cells = (r: TaskRow) => memo.get(r) ?? (memo.set(r, cellsOf(r)), memo.get(r)!);
  function cellsOf(r: TaskRow) {
    const t = r.task;
    const title = t?.title || r.title;
    const page = to(r);
    const noTask = !page && !r.wasSplit;
    const status = t ? statusOf({ ...t, shown: r.shown ?? t.shown }, props.needed) : (r.shown ?? (r.refusedReason ? "refused" : null));
    return {
      name: (
        <>
          {t && page ? (
            <TitleLink to={page} title={title ?? ""} id={t.id} name={t.name} />
          ) : page ? (
            <Anchor component={Link} to={page} fw={500} size="sm">{title || r.issueRef}</Anchor>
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
          {/* The issue key has a line of its own, under a title that is a link or not. A planning run has none. */}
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
      owner: r.owner ? <Text size="sm">{r.owner}</Text> : null,
      inSandbox: r.sandboxSince ? <Text size="sm">{stopwatch(now - Date.parse(r.sandboxSince))}</Text> : null,
      waitsOn: <Stack gap={2}>{(r.dependsOn ?? []).map((d) => <IssueLink key={d} issueRef={d} />)}</Stack>,
      updated: changedOf(r) ? <Text size="sm" c="dimmed">{dateTimeWithZone(changedOf(r)!)}</Text> : null,
    };
  }

  const col = (key: SortColumn | undefined, label: string, cell: (r: TaskRow) => ReactNode, more: Partial<Column<TaskRow>> = {}): Column<TaskRow> => ({
    key: key ?? label,
    label,
    cell,
    ...(key && props.sort ? { value: (r: TaskRow) => valueOf(r, key), first: FIRST[key] } : {}),
    ...more,
  });
  const columns: Column<TaskRow>[] = [
    col("name", "Task", (r) => cells(r).name, { name: true }),
    ...(cols.issueState ? [col("issueState", "Issue state", (r) => cells(r).issueState, { info: TIPS.issueState })] : []),
    col("status", "Status", (r) => cells(r).status, { cellProps: { maw: 320 } }),
    ...(cols.why ? [col("why", "Why it is waiting", (r) => cells(r).waits, { cellProps: { maw: 360 } })] : []),
    ...(cols.repo ? [col("repo", "Repo", (r) => cells(r).repo)] : []),
    ...(cols.owner ? [col(undefined, "Goal's owner", (r) => cells(r).owner)] : []),
    col("pr", "Pull request", (r) => cells(r).pr),
    col("ran", "Running time", (r) => cells(r).ran, { info: TIPS.runningTime }),
    ...(cols.inSandbox ? [col(undefined, "In its task sandbox", (r) => cells(r).inSandbox)] : []),
    ...(cols.waitsOn ? [col("waitsOn", "Waits on", (r) => cells(r).waitsOn, { info: TIPS.waitsOn, cellProps: { "data-testid": "waits-on" } })] : []),
    ...(cols.updated ? [col("updated", "Last updated", (r) => cells(r).updated)] : []),
  ];

  return (
    <>
      <ColumnTable
        rows={rows}
        columns={columns}
        rowKey={(r) => r.key}
        sort={props.sort ? sort : undefined}
        lead={props.select ? (r) => held(r, props.select!(r)) : undefined}
        trail={props.actions ? (r) => held(r, props.actions!(r)) : undefined}
        cardActions={(r) => {
          const actions = [props.select?.(r), props.actions?.(r)].filter(Boolean).map((node) => held(r, node));
          return actions.length ? actions : undefined;
        }}
        picked={props.picked}
        rowProps={(r, i) => {
          const path = to(r);
          const panel = !path ? r.opens : undefined;
          return {
            "data-testid": r.testId,
            "data-picked": props.picked === i || undefined,
            role: path ? "link" : undefined,
            tabIndex: path ? 0 : undefined,
            "aria-label": path ? `Open task ${r.task?.title ?? r.task?.id ?? r.title ?? r.issueRef}` : undefined,
            bg: props.picked === i ? "var(--mantine-color-default-hover)" : undefined,
            onClick: path ? (e) => !own(e.target) && open(r, e.ctrlKey || e.metaKey) : panel ? (e) => !own(e.target) && panel.open() : undefined,
            onKeyDown: path ? (e) => e.key === "Enter" && !own(e.target) && open(r, e.ctrlKey || e.metaKey) : undefined,
            ...(point && { onMouseEnter: () => point(r), onMouseLeave: () => point(null), onFocus: () => point(r), onBlur: () => point(null) }),
            style: {
              cursor: path || panel ? "pointer" : "default",
              boxShadow: isRunning(r.task) ? "inset 3px 0 0 var(--mantine-color-teal-6)" : undefined,
            },
          };
        }}
      />
      {props.pageSize ? <div ref={sentinel} /> : null}
    </>
  );
}
