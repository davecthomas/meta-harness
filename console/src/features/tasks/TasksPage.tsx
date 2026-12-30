import { type ReactNode, useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { useMediaQuery } from "@mantine/hooks";
import { Anchor, Badge, Button, Checkbox, Group, SegmentedControl, Text } from "@mantine/core";
import { api, type TaskStage } from "../../api";
import { refused } from "../../client";
import { useData } from "../../data";
import { PartlyDone, type Run } from "../../action";
import { Refreshing } from "../../components/Refreshing";
import { useTaskPages } from "./taskPages";
import { TileGrid, type TileSize } from "../../components/TileGrid";
import { SideScroll } from "../../components/SideScroll";
import { VerdictBadge } from "./words";
import { WaitLine } from "./WaitLine";
import { plainKey, useRowKeys } from "../../components/rowKeys";
import { Empty, ErrorAlert, PageHeader, usePageTitle } from "../../components/ui";
import { NoticesFor } from "../../components/NoticesFor";
import { useNeededTasks } from "./shownStatus";
import { TaskList, type TaskRow } from "./TaskList";
import { useSort } from "../../components/sort";
import { withParam } from "../../components/withParam";
import type { TaskSort } from "./api";
import { ConfirmButton } from "../../components/ConfirmButton";
import { described } from "../../commands";
import { TASK } from "./taskCommands";

// Each tab: its key, its label, the stages it shows (the server's, as the goal Board's columns), and whether it
// lists only the tasks that wait on a person. A task with a pull request, open or merged, is In review until it
// ends, through its fix rounds. Which task waits on you is the list of needs' to say (needsYou.ts): the tab lists the
// tasks it asks about, the ones whose status reads Needs you.
const FILTERS: [string, string, TaskStage[], boolean?][] = [
  ["yours", "Waits on you", [], true],
  ["running", "Running", ["running"]],
  ["review", "In review", ["review"]],
  ["waiting", "Queued or blocked", ["queued"]],
  ["ended", "Ended", ["done", "stopped"]],
  ["all", "All", []],
];
const VIEWS = [
  { value: "list", label: "List" },
  { value: "1", label: "1 up" },
  { value: "4", label: "4 up" },
  { value: "16", label: "16 up" },
  { value: "32", label: "32 up" },
];
// The sort keys the server takes for each heading, and the columns each tab draws. Why it is waiting shows on
// Queued or blocked only: a sort by it on another tab goes back to Last updated.
const SERVER_SORT: Record<string, TaskSort> = { name: "title", status: "status", why: "why_waiting", repo: "repo", pr: "pull_request", ran: "running_time", updated: "last_updated" };
const LATEST: { column: string; direction: 1 | -1 } = { column: "updated", direction: -1 };
const STREAM_COLORS: Record<string, string> = { live: "teal", connecting: "yellow", reconnecting: "orange", idle: "gray" };

// Tasks as a list or as terminal tiles, 4, 16 or 32 up. Both read ahead as you scroll.
// What each tab says when it has no task: why there is none, and where tasks come from.
const NONE: Record<string, ReactNode> = {
  running: <>No tasks are running. A task starts when an active goal has an open issue and Muxxy has room to run it. <Anchor component={Link} to="/goals">Goals</Anchor></>,
  waiting: "No tasks are waiting to start. A task waits here when Muxxy is already running as many tasks as it allows. It also waits when it depends on an issue that is still open.",
  yours: "Nothing waits on you. A task shows here when the Task Manager needs you to act, with the button for its next step.",
  review: "No task is in review. A task shows here once its pull request opens, and stays until it ends.",
  ended: "No task has ended yet. A task ends when it is done, fails or is canceled, or when its review is left unresolved.",
  all: <>No tasks yet. Muxxy makes a task for each open issue in an active goal. <Anchor component={Link} to="/goals/new">New goal</Anchor></>,
};

export function TasksPage() {
  usePageTitle("Tasks");
  const needed = useNeededTasks();
  const [params, setParams] = useSearchParams();
  const waiting = params.get("show") === "waiting";
  // Tiles need room: below the sm breakpoint the page shows the list, and the address stays as it is.
  const wide = useMediaQuery("(min-width: 48em)", true, { getInitialValueInEffect: false });
  const asked_tiles = params.get("view") === "tiles";
  const tiles = asked_tiles && wide;
  // No size in the URL: Auto, which follows how many tasks the tab lists. A size the operator picks stays.
  const picked_size = [1, 4, 16, 32].find((s) => String(s) === params.get("size")) as TileSize | undefined;
  const auto = picked_size === undefined;
  const filter = FILTERS.find(([key]) => key === (params.get("show") ?? "running")) ?? FILTERS[1];
  const [streamState, setStreamState] = useState("idle");
  // The tasks checked to clear.
  const [picked, setPicked] = useState<Set<string>>(new Set());

  // The store reads the list again when a task changes: a pause, a run ending, a review.
  const asked = useMemo(() => [...needed].sort(), [needed]);
  // The tabs' tile views keep the server's order: they send no sort.
  const sort = useSort(waiting ? ["name", "status", "why", "repo", "pr", "ran", "updated"] : ["name", "status", "repo", "pr", "ran", "updated"], LATEST);
  const sent = tiles ? undefined : { sort: SERVER_SORT[sort.column], descending: sort.direction === -1 };
  const tasks = useTaskPages(
    { stages: filter[2], ids: filter[3] ? asked : undefined, ...sent },
    tiles ? (picked_size ?? 32) : 50,
    `${filter[0]}:${tiles}:${picked_size ?? "auto"}:${filter[3] ? asked.join(",") : ""}:${sent ? `${sent.sort}:${sent.descending}` : ""}`,
  );
  // Clear shows on each task whose run ended at its pull request (the server's `clearable`), on any tab.
  const clearable = !tiles && tasks.items.some((t) => t.clearable);
  const size: TileSize = picked_size ?? autoSize(tasks.total ?? 0);
  // 1 up shows one task at a time, the newest first, with previous and next.
  const newestFirst = [...tasks.items].sort((a, b) => b.created_at.localeCompare(a.created_at));
  const [one, setOne] = useState(0);
  useEffect(() => setOne(0), [tasks.total, filter[0]]);
  const at = Math.min(one, Math.max(0, newestFirst.length - 1));
  useEffect(() => {
    if (!tiles || size !== 1) return;
    const key = (e: KeyboardEvent) => {
      if (!plainKey(e)) return;
      if (e.key === "[") setOne((i) => Math.max(0, i - 1));
      if (e.key === "]") setOne((i) => Math.min(newestFirst.length - 1, i + 1));
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [tiles, size, newestFirst.length]);

  const showVerdicts = !tiles && (filter[0] === "review" || filter[0] === "ended");

  // Clears each checked task in turn with the task's Clear (taskCommands.ts), through the dialog's `run`: its
  // button is busy until the list shows them all. The dialog says how many it clears, as the command's cannot.
  // One that cannot be cleared stays checked and the rest go on. The dialog says why with the error of a send with
  // no answer when there is one, since its next step is to check the page first. Once some were cleared, it says
  // how many and which stay checked, and never that nothing changed (PartlyDone, action.ts).
  async function clearPicked(run: Run) {
    const ids = [...picked];
    const failed: { id: string; err: unknown }[] = [];
    for (const id of ids) {
      try {
        await run(described(TASK.clear, { task: id }));
      } catch (err) {
        failed.push({ id, err });
      }
    }
    setPicked(new Set(failed.map((f) => f.id)));
    if (!failed.length) return;
    const carrier = (failed.find((f) => !refused(f.err)) ?? failed[0]).err;
    const cleared = ids.length - failed.length;
    if (!cleared) throw carrier;
    const left = failed.map((f) => tasks.items.find((t) => t.id === f.id)?.title ?? f.id);
    const names = left.length > 1 ? `${left.slice(0, -1).join(", ")} and ${left[left.length - 1]}` : left[0];
    throw new PartlyDone(carrier, `Muxxy cleared ${cleared} of ${ids.length} tasks. It could not clear ${names}, so ${left.length > 1 ? "they stay" : "it stays"} checked.`);
  }

  function set(next: { show?: string; view?: string }) {
    const view = next.view ?? (asked_tiles ? (auto ? "auto" : String(size)) : "list");
    // Each part is set on its own, so the sort stays with the tab and the view.
    let to = withParam(params, "show", next.show ?? filter[0]);
    to = withParam(to, "view", view === "list" ? "list" : "tiles");
    to = withParam(to, "size", view === "list" || view === "auto" ? null : view);
    setParams(to);
  }

  // j and k move through the list, Enter opens the task picked.
  const navigate = useNavigate();
  const row = useRowKeys(tiles ? 0 : tasks.items.length, (i) => navigate(`/tasks/${tasks.items[i].id}`));

  const rows: TaskRow[] = tasks.items.map((t) => ({
    key: t.id,
    task: t,
    // A planner task works for its goal, and its ref is Muxxy's own: no issue to show.
    issueRef: t.task_type === "plan" ? undefined : t.external_ref,
  }));
  function clearBox(t: (typeof tasks.items)[number]) {
    return (
      <Checkbox
        aria-label={`Clear ${t.title}`}
        checked={picked.has(t.id)}
        onChange={(e) => {
          const on = e.currentTarget.checked;
          setPicked((now) => {
            const next = new Set(now);
            if (on) next.add(t.id);
            else next.delete(t.id);
            return next;
          });
        }}
      />
    );
  }

  return (
    <>
      <PageHeader title="Tasks" />
      <Group mb="md" justify="space-between" wrap="wrap" gap="sm">
        <SideScroll chosen={filter[0]}>
          <SegmentedControl value={filter[0]} onChange={(show) => set({ show })} data={FILTERS.map(([value, label]) => ({ value, label }))} />
        </SideScroll>
        <Group gap="sm">
          {tiles && <Badge variant="dot" color={STREAM_COLORS[streamState] ?? "gray"} tt="none">{streamState}</Badge>}
          <Refreshing on={tasks.refreshing} />
          {tasks.total !== null && <Text size="sm" c="dimmed">{tasks.items.length} of {tasks.total}</Text>}
          {wide && <SegmentedControl
            value={tiles ? (auto ? "auto" : String(size)) : "list"}
            onChange={(view) => set({ view })}
            data={[VIEWS[0], { value: "auto", label: `Auto (${size} up)` }, ...VIEWS.slice(1)]}
          />}
        </Group>
      </Group>
      <ErrorAlert error={tasks.error} />
      <NoticesFor tasks={tasks.items.map((t) => t.id)} />
      {clearable && tasks.items.length > 0 && (
        <Group mb="sm" gap="sm">
          <ConfirmButton
            label={`Clear selected (${picked.size})`}
            title={`Clear ${picked.size} ${picked.size === 1 ? "task" : "tasks"}?`}
            says={`This ends the ${picked.size} selected ${picked.size === 1 ? "task" : "tasks"}. It marks a task done if its pull request merged, and cancels any other. Their pull requests stay as they are on GitHub. You can retry a canceled task from its page.`}
            confirm={`Clear ${picked.size}`}
            cancel="Keep them"
            size="xs"
            variant="light"
            disabled={!picked.size}
            onConfirm={clearPicked}
          />
          <Text size="sm" c="dimmed">Clearing a task marks it done if its pull request merged, and cancels it if not. The pull request stays on GitHub.</Text>
        </Group>
      )}
      {tasks.total === 0 && <Empty>{NONE[filter[0]] ?? "No tasks here."}</Empty>}

      {tiles ? (
        <>
          {size === 1 && newestFirst.length > 1 && (
            <Group gap="xs" mb="xs">
              <Button size="compact-sm" variant="default" disabled={at === 0} onClick={() => setOne(at - 1)}>Previous [</Button>
              <Text size="sm" c="dimmed">{at + 1} of {newestFirst.length}</Text>
              <Button size="compact-sm" variant="default" disabled={at >= newestFirst.length - 1} onClick={() => setOne(at + 1)}>Next ]</Button>
            </Group>
          )}
          <TileGrid tasks={size === 1 ? newestFirst.slice(at, at + 1) : tasks.items} size={size} needed={needed} onStreamState={setStreamState} />
        </>
      ) : (
        tasks.items.length > 0 && (
          <TaskList
            rows={rows}
            needed={needed}
            columns={{ repo: true, why: waiting, updated: true }}
            sort={sort}
            picked={row ?? undefined}
            select={clearable ? (r) => (r.task!.clearable ? clearBox(r.task!) : null) : undefined}
            statusExtra={(r) => (
              <>
                {showVerdicts && r.task!.pr_url && <LatestVerdict taskId={r.key} />}
                {!waiting && <WaitLine task={r.task!} />}
              </>
            )}
          />
        )
      )}
      <div ref={tasks.sentinel} style={{ minHeight: 24 }}>
        {!tasks.done && tasks.total !== null && <Text size="sm" c="dimmed" py="sm">Loading more…</Text>}
      </div>
    </>
  );
}

// A task's latest review verdict, on In review and Ended: one copy with the task's own page, read again when the
// task changes. Nothing shows while it reads, or when no round has a verdict.
function LatestVerdict({ taskId }: { taskId: string }) {
  const verdict = useData(api.reviews(taskId)).data?.at(-1)?.verdict;
  return verdict ? <VerdictBadge verdict={verdict} /> : null;
}

// The tile size Auto picks from how many tasks there are: one fills the page, a few share it.
export function autoSize(count: number): TileSize {
  return count <= 1 ? 1 : count <= 4 ? 4 : 16;
}
