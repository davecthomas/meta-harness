import { errorText } from "../../components/ReadFailed";
import { type ReactNode, useEffect, useState } from "react";
import { useWorkChanged } from "../goals/goalSync";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { useMediaQuery } from "@mantine/hooks";
import { Anchor, Alert, Badge, Button, Checkbox, Group, SegmentedControl, Table, Text } from "@mantine/core";
import { api } from "../../api";
import { useInfinite } from "../../hooks";
import { TileGrid, type TileSize } from "../../components/TileGrid";
import { SideScroll } from "../../components/SideScroll";
import { VerdictBadge } from "./words";
import { waitReason } from "./WaitingToStart";
import { WaitLine } from "./WaitLine";
import { useRowKeys } from "../../components/CommandPalette";
import { DataTable, Empty, ErrorAlert, IssueLink, PageHeader, PrLink, StatusBadge, TitleLink, when, NameCell, usePageTitle } from "../../components/ui";
import { statusOf, useNeededTasks } from "./shownStatus";
import { RowCards } from "../../components/RowCards";
import { ConfirmButton } from "../../components/ConfirmButton";
import { useNow } from "../../clock";
import { formatRunning } from "../goals/RunningTimer";

// Each tab: its key, its label, the statuses it shows, whether the tasks have a pull request, and whether it
// lists only the tasks that wait on a person. "Running" is every task whose workflow is working on it, first
// run or review loop (a running task with a pull request shows as in review). "Pull request open" is the tasks
// whose workflow ended at their pull request: ready or review_unresolved. Which of them waits on you is the Task
// Manager's to say (has_it=operator), under "Waits on you".
const FILTERS: [string, string, string[], boolean | undefined, boolean?][] = [
  ["yours", "Waits on you", [], undefined, true],
  ["running", "Running", ["running", "taken_over"], undefined],
  ["waiting", "Queued or blocked", ["queued", "blocked"], undefined],
  ["ready", "Pull request open", ["ready", "review_unresolved"], undefined],
  ["ended", "Ended", ["closed", "failed", "canceled"], undefined],
  ["all", "All", [], undefined],
];
const VIEWS = [
  { value: "list", label: "List" },
  { value: "1", label: "1 up" },
  { value: "4", label: "4 up" },
  { value: "16", label: "16 up" },
  { value: "32", label: "32 up" },
];
const STREAM_COLORS: Record<string, string> = { live: "teal", connecting: "yellow", reconnecting: "orange", idle: "gray" };

// Tasks as a list or as terminal tiles, 4, 16 or 32 up. Both read ahead as you scroll.
// What each tab says when it has no task: why there is none, and where tasks come from.
const NONE: Record<string, ReactNode> = {
  running: <>No tasks are running. A task starts when an active goal has an open issue and Muxxy has room to run it. <Anchor component={Link} to="/goals">Goals</Anchor></>,
  waiting: "No tasks are waiting to start. A task waits here when Muxxy is already running as many tasks as it allows. It also waits when it depends on an issue that is still open.",
  yours: "Nothing waits on you. A task shows here when the Task Manager needs you to act, with the button for its next step.",
  ready: "No task has a pull request open with its run ended. A task shows here when its review passed, or when its review left findings.",
  ended: "No task has ended yet. A task ends when its pull request merges, it fails, or it is canceled.",
  all: <>No tasks yet. Muxxy makes a task for each open issue in an active goal. <Anchor component={Link} to="/goals/new">New goal</Anchor></>,
};

export function TasksPage() {
  usePageTitle("Tasks");
  const needed = useNeededTasks();
  const [params, setParams] = useSearchParams();
  // Tiles need room: below the sm breakpoint the page shows the list, and the address stays as it is.
  const wide = useMediaQuery("(min-width: 48em)", true, { getInitialValueInEffect: false });
  const asked_tiles = params.get("view") === "tiles";
  const tiles = asked_tiles && wide;
  // No size in the URL: Auto, which follows how many tasks the tab lists. A size the operator picks stays.
  const picked_size = [1, 4, 16, 32].find((s) => String(s) === params.get("size")) as TileSize | undefined;
  const auto = picked_size === undefined;
  const filter = FILTERS.find(([key]) => key === (params.get("show") ?? "running")) ?? FILTERS[1];
  const [streamState, setStreamState] = useState("idle");
  // On "Pull request open": the tasks checked to clear, and what clearing could not do.
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [clearing, setClearing] = useState(false);
  const [unclear, setUnclear] = useState<string[]>([]);
  const [reload, setReload] = useState(0);
  const clearable = filter[0] === "ready" && !tiles;
  // On Pull request open and Ended, each task's latest review verdict, read for the tasks listed.
  const [verdicts, setVerdicts] = useState<Record<string, string>>({});

  const tasks = useInfinite(
    (offset, limit) => api.tasks({ statuses: filter[2], pr: filter[3], hasIt: filter[4] ? "operator" : undefined }, offset, limit),
    tiles ? (picked_size ?? 32) : 50,
    `${filter[0]}:${tiles}:${picked_size ?? "auto"}:${reload}`,
  );
  // Every status on the page changes with the work (goalSync.ts): a pause, a run ending, a review.
  useWorkChanged(() => void tasks.refresh());
  const size: TileSize = picked_size ?? autoSize(tasks.total ?? 0);
  // 1 up shows one task at a time, the newest first, with previous and next.
  const newestFirst = [...tasks.items].sort((a, b) => b.created_at.localeCompare(a.created_at));
  const [one, setOne] = useState(0);
  useEffect(() => setOne(0), [tasks.total, filter[0]]);
  const at = Math.min(one, Math.max(0, newestFirst.length - 1));
  useEffect(() => {
    if (!tiles || size !== 1) return;
    const key = (e: KeyboardEvent) => {
      if (e.target instanceof HTMLInputElement || e.target instanceof HTMLTextAreaElement) return;
      if (e.key === "[") setOne((i) => Math.max(0, i - 1));
      if (e.key === "]") setOne((i) => Math.min(newestFirst.length - 1, i + 1));
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [tiles, size, newestFirst.length]);

  const showVerdicts = !tiles && (filter[0] === "ready" || filter[0] === "ended");
  const reviewed = tasks.items.filter((t) => t.pr_url && verdicts[t.id] === undefined).map((t) => t.id);
  useEffect(() => {
    if (!showVerdicts || !reviewed.length) return;
    let stale = false;
    for (const id of reviewed) {
      api.reviews(id).then(
        (rounds) => !stale && setVerdicts((v) => ({ ...v, [id]: (rounds ?? []).at(-1)?.verdict ?? "" })),
        () => !stale && setVerdicts((v) => ({ ...v, [id]: "" })),
      );
    }
    return () => {
      stale = true;
    };
  }, [showVerdicts, reviewed.join(",")]); // eslint-disable-line react-hooks/exhaustive-deps

  async function clearPicked() {
    setClearing(true);
    const failed: string[] = [];
    for (const id of picked) {
      try {
        await api.clearTask(id);
      } catch (err) {
        failed.push(`${id}: ${errorText(err)}`);
      }
    }
    setUnclear(failed);
    setPicked(new Set());
    setClearing(false);
    setReload((n) => n + 1);
  }

  function set(next: { show?: string; view?: string }) {
    const view = next.view ?? (asked_tiles ? (auto ? "auto" : String(size)) : "list");
    setParams({
      show: next.show ?? filter[0],
      ...(view === "list" ? { view: "list" } : view === "auto" ? { view: "tiles" } : { view: "tiles", size: view }),
    });
  }

  // j and k move through the list, Enter opens the task picked.
  const navigate = useNavigate();
  const row = useRowKeys(tiles ? 0 : tasks.items.length, (i) => navigate(`/tasks/${tasks.items[i].id}`));

  const waiting = filter[0] === "waiting";
  // One clock for every row, ticking only while a listed task is running.
  const now = useNow(tasks.items.some((t) => !!t.running_since));
  // What each column shows for a task, for the table's cells and the phone's cards alike.
  function taskCells(t: (typeof tasks.items)[number]) {
    return {
      name: <TitleLink to={`/tasks/${t.id}`} title={t.title} id={t.id} name={t.name} />,
      status: (
        <>
          <Group gap={4} wrap="nowrap">
            <StatusBadge status={statusOf(t, needed)} />
            {showVerdicts && verdicts[t.id] && <VerdictBadge verdict={verdicts[t.id]} />}
          </Group>
          {!waiting && <WaitLine task={t} />}
        </>
      ),
      waits: <Text size="sm">{waitReason(t)}</Text>,
      repo: <Text ff="monospace" size="xs">{t.repo}</Text>,
      // A planner task works for its goal, and its ref is Muxxy's own: no issue to show.
      issue: t.task_type === "plan" ? null : <IssueLink issueRef={t.external_ref} />,
      pr: t.pr_url ? <PrLink url={t.pr_url} /> : null,
      ran: <Text size="sm">{runningTime(t, now)}</Text>,
      updated: <Text size="sm" c="dimmed">{when(t.updated_at)}</Text>,
    };
  }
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
          {tasks.total !== null && <Text size="sm" c="dimmed">{tasks.items.length} of {tasks.total}</Text>}
          {wide && <SegmentedControl
            value={tiles ? (auto ? "auto" : String(size)) : "list"}
            onChange={(view) => set({ view })}
            data={[VIEWS[0], { value: "auto", label: `Auto (${size} up)` }, ...VIEWS.slice(1)]}
          />}
        </Group>
      </Group>
      <ErrorAlert error={tasks.error} />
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
            loading={clearing}
            onConfirm={() => clearPicked()}
          />
          <Text size="sm" c="dimmed">Clearing a task marks it done if its pull request merged, and cancels it if not. The pull request stays on GitHub.</Text>
        </Group>
      )}
      {unclear.length > 0 && (
        <Alert color="red" mb="sm" title="Muxxy could not clear these tasks. Try again.">{unclear.map((u) => <Text key={u} size="sm">{u}</Text>)}</Alert>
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
          <RowCards
            table={
              <DataTable head={[...(clearable ? [""] : []), "Task", "Status", ...(waiting ? ["Why it is waiting"] : []), "Repo", "Issue", "Pull request", "Running time", "Updated"]}>
                {tasks.items.map((t, i) => {
                  const c = taskCells(t);
                  return (
                    <Table.Tr key={t.id} data-picked={row === i || undefined} bg={row === i ? "var(--mantine-color-default-hover)" : undefined}>
                      {clearable && <Table.Td w={36}>{clearBox(t)}</Table.Td>}
                      <NameCell>{c.name}</NameCell>
                      <Table.Td maw={320}>{c.status}</Table.Td>
                      {waiting && <Table.Td maw={360}>{c.waits}</Table.Td>}
                      <Table.Td>{c.repo}</Table.Td>
                      <Table.Td>{c.issue}</Table.Td>
                      <Table.Td>{c.pr}</Table.Td>
                      <Table.Td>{c.ran}</Table.Td>
                      <Table.Td>{c.updated}</Table.Td>
                    </Table.Tr>
                  );
                })}
              </DataTable>
            }
            cards={tasks.items.map((t, i) => {
              const c = taskCells(t);
              return {
                key: t.id,
                name: c.name,
                picked: row === i,
                fields: [
                  ["Status", c.status],
                  ...(waiting ? ([["Why it is waiting", c.waits]] as [string, ReactNode][]) : []),
                  ["Repo", c.repo],
                  ["Issue", c.issue],
                  ["Pull request", c.pr],
                  ["Running time", c.ran],
                  ["Updated", c.updated],
                ],
                actions: clearable ? clearBox(t) : undefined,
              };
            })}
          />
        )
      )}
      <div ref={tasks.sentinel} style={{ minHeight: 24 }}>
        {!tasks.done && tasks.total !== null && <Text size="sm" c="dimmed" py="sm">Loading more…</Text>}
      </div>
    </>
  );
}

// The tile size Auto picks from how many tasks there are: one fills the page, a few share it.
export function autoSize(count: number): TileSize {
  return count <= 1 ? 1 : count <= 4 ? 4 : 16;
}

// The time a task has run: its finished runs plus the run going now. A dash when it never ran.
export function runningTime(t: { run_seconds?: number; running_since?: string | null }, now: number): string {
  const since = t.running_since ? Date.parse(t.running_since) : NaN;
  const live = Number.isNaN(since) ? 0 : Math.max(0, now - since) / 1000;
  const total = (t.run_seconds ?? 0) + live;
  return total > 0 || !Number.isNaN(since) ? formatRunning(total) : "–";
}
