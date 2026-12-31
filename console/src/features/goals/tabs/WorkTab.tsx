// Created by the meta-harness in run t-0dc1dc0e11de:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { useNeededTasks } from "../../tasks/shownStatus";
import { TaskList, type TaskRow } from "../../tasks/TaskList";
import { withTasks } from "../issueTasks";
import { type ReactNode, useMemo } from "react";
import { useChosenOnce } from "../chosenOnce";
import { Link } from "react-router-dom";
import { Anchor, Badge, Button, Group, Loader, SegmentedControl, Table, Text } from "@mantine/core";
import { needsOfGoal, useNeedsYou } from "../../overview/needsYou";
import { UnstickGoal } from "../Unstick";
import { GoalBoard, GoalGraph, GoalProgress, boardHides, hasCard, servedNeed } from "../GoalBoard";
import { showAllCards, useAllCards } from "../boardLimit";
import { heldBy, useOutside } from "../../../components/Outside";
import { HolderLink } from "../HolderLink";
import { GoalFailures } from "../GoalFailures";
import { NotReadyIssues } from "../NotReady";
import { SetAsideIssues } from "../SetAside";
import { MovedIssues } from "../MovedIssues";
import { RemovedIssues } from "../RemovedIssues";
import { HeldActions } from "../sizing";
import { RemoveIssue } from "../RemoveIssue";
import { UndoSplit, UndoSplits } from "../UndoSplit";
import { SplitNote } from "../SplitNote";
import { IssueOpensProvider, LinkedIssue, opensPanel } from "../IssueOpens";
import { originals } from "../splits";
import { api, refLabel, trackerTitle } from "../../../api";
import { DataTable, Empty, IssueLink, ScrollFold, SectionTitle } from "../../../components/ui";
import { useData } from "../../../data";
import { useNow } from "../../../clock";
import type { GoalTabProps } from "./types";
import { changeLink } from "../changeLink";
import { noTasksSaid, useTakesByLabel } from "../noTasks";
import { dateTimeWithZone, duration } from "../../../display";
import { Notice } from "../../../components/Notice";

// When the board last refreshed, counted up each second, or why its latest refresh failed.
function Refreshed({ at, error }: { at: number | null; error: string | null }) {
  const now = useNow();
  // While an outside system is down a failed refresh is no alarm: the board keeps what it shows.
  const down = useOutside();
  if (error) return <Text size="xs" c={down.length ? "dimmed" : "red"} data-testid="refreshed">not refreshed: {error}</Text>;
  if (at === null) return null;
  return <Text size="xs" c="dimmed" data-testid="refreshed">updated {now - at < 1500 ? "just now" : `${duration(now - at)} ago`}</Text>;
}

// The goal's issues in a box that scrolls and folds once there are some; an empty goal's one line needs no box.
// split: how many of them were split into tasks, which the progress above counts in their place.
function ListBox({ count, split, also, children }: { count: number; split: number; also?: ReactNode; children: ReactNode }) {
  return <ScrollFold count={count} also={also} what={`the ${count} issues${split ? ` (${split} split into tasks)` : ""}`}>{children}</ScrollFold>;
}

// The goal's work: what is stuck, failed or set aside, how far it has come, and its issues as a board, graph or table.
export function WorkTab(props: GoalTabProps) {
  const { goal, tasks, ownTasks, open, changes, status, spend, taskSteps, waiting, states, refreshed, refreshError, reload, showSpend } = props;
  const needed = useNeededTasks();
  const byLabel = useTakesByLabel(goal);
  // The issues another goal has now, from the progress read the page shares.
  const moved = useData(api.goalIssuesChecked(goal.id)).data?.moved ?? [];
  // Every row with its task, so the board, the graph and the table open the task, not the tracker.
  const progress = useMemo(() => withTasks(props.progress, tasks), [props.progress, tasks]);
  // The goal's needs, from the one list every page reads: what puts an issue in Needs attention.
  const { items: needItems, error: needsError, reload: readNeedsAgain } = useNeedsYou();
  const goalNeeds = useMemo(() => needsOfGoal(needItems, goal.id), [needItems, goal.id]);
  // An active goal opens on its board; any other on the table. Chosen once per goal, until the operator picks a view.
  const [chosenView, setView] = useChosenOnce<"board" | "graph" | "table">(goal.id, goal.status === "active" ? "board" : "table");
  const shownView = chosenView ?? "table";
  // The issues the goal works on: one that is not ready is listed apart, and is not counted as left to do.
  const working = useMemo(() => (progress ?? []).filter((i) => !i.waits_for_status && !i.set_aside), [progress]);
  // The Board and the Graph also show what the goal set aside, in Stopped; the progress counts do not.
  // The goal's own tasks (a document's review, a planning run) are drawn with them: they have no issue.
  const own = useMemo(() => ownTasks ?? [], [ownTasks]);
  const counted = useMemo(() => [...working, ...own], [working, own]);
  const onBoard = useMemo(() => [...(progress ?? []).filter((i) => !i.waits_for_status), ...own], [progress, own]);
  // What each issue is called and was split into or from, for the table, whose rows hold neither.
  const byRef = useMemo(() => new Map((progress ?? []).map((i) => [i.ref, i])), [progress]);
  const splitFrom = useMemo(() => originals(progress ?? []), [progress]);
  // A goal's issues are all in one response; the table shows them 50 at a time.
  const issues = useMemo(() => withTasks(goal.issues ?? [], tasks) ?? [], [goal, tasks]);
  const drawn = issues.length + own.length;
  // The Board and the Graph are drawn from the issues' progress, which comes after the goal. Until it does, the page
  // says so: the Table drawn in their place looked like another tab. If that read fails, the Table shows what is known.
  const allCards = useAllCards(goal.id);
  const hiding = shownView === "board" && !allCards && boardHides(onBoard);
  const awaited = shownView !== "table" && !progress && !refreshError;
  // The table keeps only the row order; each row is read live from issues or own by key, so it never shows stale text.
  const issueByKey = useMemo(() => new Map(issues.map((i) => [i.ref, i])), [issues]);
  const ownByKey = useMemo(() => new Map(own.map((t) => [t.ref, t])), [own]);
  // Issues and the goal's own tasks together, in the order the goal lists them. TaskList sorts every one of them.
  const keys = useMemo(() => [...issues.map((i) => i.ref), ...own.map((t) => t.ref)], [issues, own]);
  return (
    <>
      <LinkedIssue goalId={goal.id} byRef={progress ? byRef : null} moved={moved} error={refreshError} />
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
                  <Table.Td><Text size="sm" c="dimmed">{dateTimeWithZone(i.updated_at)}</Text></Table.Td>
                  <Table.Td>
                    {i.held_by && <HolderLink id={i.held_by} size="xs" />}
                  </Table.Td>
                </Table.Tr>
              ))}
            </DataTable>
          ) : (
            <Empty>
              No open issue has the label <Badge variant="outline" tt="none" radius="sm">{goal.label}</Badge> in the goal's repos yet. Add the label to an issue, or pick issues with {changes ? <Anchor component={Link} to={changeLink(goal.id, 3)}>Change goal</Anchor> : "Change goal"}.
            </Empty>
          )}
        </>
      )}

      <div id="goal-issues" />
      <SectionTitle
        right={
          drawn > 0 && (
            <Group gap="md">
            {states && (
              <Text size="xs" c="dimmed" data-testid="states-checked">
                {states.complete ? "issue states read from " + trackerTitle(goal.tracker ?? "github") : "some issue states could not be read from " + trackerTitle(goal.tracker ?? "github") + "; last tried"} {dateTimeWithZone(states.at)}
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
        <Notice tone="warning" title="What needs you could not be read" mb="sm">
          <Group gap="sm"><Text size="sm">{`Until Muxxy can read that list, no issue shows under Needs attention: ${needsError}`}</Text><Button size="xs" variant="default" onClick={readNeedsAgain}>Try again</Button></Group>
        </Notice>
      )}
      {changes && !heldBy(goal) && <UnstickGoal goalId={goal.id} onChanged={() => reload()} />}
      {progress && <GoalFailures issues={progress} tasks={tasks} need={servedNeed(goalNeeds)} ended={!open} onChanged={() => reload()} />}
      {progress && <NotReadyIssues goalId={goal.id} issues={progress} readOnly={!changes} onChanged={() => reload()} />}
      {counted.length > 0 && <GoalProgress issues={counted} all={progress ?? undefined} spend={spend} budget={goal.max_usd} goal={goal} moved={moved.length} onSpend={() => showSpend()} />}
      <ListBox
        count={drawn}
        also={hiding ? <Anchor component="button" type="button" size="sm" onClick={() => showAllCards(goal.id)}>Show all</Anchor> : undefined}
        split={(progress ?? []).filter((i) => !hasCard(i)).length}>
      {drawn > 0 && awaited ? (
        <Group gap="xs" role="status"><Loader size="xs" /><Text size="sm">Reading the issues.</Text></Group>
      ) : drawn > 0 && progress && shownView === "board" ? (
        <GoalBoard
          issues={onBoard}
          showAll={allCards}
          all={progress}
          setAsideGoalId={changes ? goal.id : undefined}
          tasks={tasks}
          spend={spend}
          steps={taskSteps}
          goalId={changes ? goal.id : undefined}
          onFixed={() => reload()}
          onRemoved={() => reload()}
          needs={goalNeeds}
          goalPaused={goal.status === "paused"}
          onNeedDone={reload}
          actions={(i) => (
            <>
              <HeldActions goalId={goal.id} label={goal.label} issue={i} readOnly={!changes} onChanged={() => reload()} />
              {changes && <UndoSplit goalId={goal.id} issue={i} onChanged={() => reload()} />}
            </>
          )}
        />
      ) : drawn > 0 && progress && shownView === "graph" ? (
        <>
          <GoalGraph issues={onBoard} all={progress} tasks={tasks} ended={!open} goalId={changes ? goal.id : undefined} onRemoved={() => reload()} needs={goalNeeds} onNeedDone={reload} />
          {changes && <UndoSplits goalId={goal.id} issues={working} onChanged={() => reload()} />}
        </>
      ) : drawn ? (
        <IssueOpensProvider issues={progress ?? []}>
        {(opener) => (
        <TaskList
          needed={needed}
          columns={{ issueState: true, waitsOn: true, updated: true }}
          sort
          pageSize={50}
          rows={keys.flatMap((key): TaskRow[] => {
            const t = ownByKey.get(key);
            const i = issueByKey.get(key);
            if (!t && !i) return [];
            if (t) {
              // The goal's own task, which no issue holds: it opens its task, with its stage under the title.
              return [{
                key: t.ref,
                changedAt: t.changed_at,
                testId: `issue-row-${t.ref}`,
                task: t.task_id ? tasks[t.task_id] : undefined,
                title: t.title ?? undefined,
                shown: t.shown ?? undefined,
                note: <Text size="xs" c="dimmed" data-testid="row-stage">{t.stage}</Text>,
              }];
            }
            if (!i) return [];
            const read = byRef.get(i.ref);
            // A split issue whose parts run in its place has no card (hasCard): its row opens its parts, with no task
            // or status of its own, as its Graph node does.
            const mine = !read || hasCard(read);
            return [{
              key: i.ref,
              changedAt: read?.changed_at,
              testId: `issue-row-${i.ref}`,
              task: mine && i.task_id ? tasks[i.task_id] : undefined,
              // The task's title, else the progress read's, else the label queue's, which has it before progress loads.
              title: read?.title || waiting?.find((w) => w.ref === i.ref)?.title,
              issueRef: i.ref,
              issueState: i.state,
              // A canceled issue shows as Canceled, as the Board's column says (planner/board.py).
              shown: mine ? (read?.column === "canceled" ? "canceled" : (read?.shown ?? undefined)) : undefined,
              refusedReason: mine ? i.refused_reason : null,
              dependsOn: i.depends_on,
              wasSplit: !!read?.was_split,
              // The served rule for what its box opens: a task's row opens the task, any other opens the panel.
              opens: read && opensPanel(read)
                ? { label: `${read.opens?.kind === "parts" ? "Show the parts of" : "Show why there is no task for"} ${read.title || refLabel(i.ref)}`, open: () => opener.show(i.ref) }
                : undefined,
              note: (read || i.repo_reason) && (
                <>
                  {read && <SplitNote issue={read} from={splitFrom.get(i.ref)} />}
                  {i.repo_reason && <Text size="xs" c="dimmed" data-testid="repo-reason">{i.repo_reason}</Text>}
                </>
              ),
            }];
          })}
          actions={(row) => {
            const read = byRef.get(row.key);
            if (!read && row.key.startsWith("task:")) return null;
            return (
              <>
                {changes && read && <UndoSplit goalId={goal.id} issue={read} onChanged={() => reload()} />}
                {changes && read && hasCard(read) && read.removable && <RemoveIssue goalId={goal.id} issueRef={row.key} effect={read?.remove_effect} onRemoved={() => reload()} />}
              </>
            );
          }}
        />
        )}
        </IssueOpensProvider>
      ) : (
        <Empty>{noTasksSaid(goal, status, byLabel, moved.length)}</Empty>
      )}
      </ListBox>
      {/* What the goal goes on without, below the issues: they matter more. */}
      {progress && <SetAsideIssues goalId={goal.id} issues={progress} readOnly={!changes} onChanged={() => reload()} />}
      <MovedIssues moved={moved} />
      <RemovedIssues goalId={goal.id} readOnly={!changes} onChanged={() => reload()} />
    </>
  );
}
