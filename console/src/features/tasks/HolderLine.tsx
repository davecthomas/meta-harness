// Created by the meta-harness in run t-37b1ae64f0a4:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { Anchor, Text } from "@mantine/core";
import { Fragment, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { api, goalTitle, type TaskHold } from "../../api";
import { TaskName } from "../../components/TaskName";
import { useData } from "../../data";

// The most files a wait names before it says how many more.
const SHOWN = 3;

// A list in words: "a", "a and b", "a, b and c".
export function joined(items: ReactNode[]): ReactNode {
  return items.map((item, n) => (
    <Fragment key={n}>
      {n > 0 && (n === items.length - 1 ? " and " : ", ")}
      {item}
    </Fragment>
  ));
}

// A link to a goal by its title. A goal that cannot be read is still linked.
export function GoalLink({ id }: { id: string }) {
  const goal = useData(api.goal(id)).data;
  return <Anchor component={Link} to={`/goals/${id}`} size="xs">{goal ? goalTitle(goal) : "Open the goal"}</Anchor>;
}

// One task a wait names: its link, and its goal when that is not the waiting task's own goal.
export function TaskAndGoal({ id, goalId }: { id: string; goalId?: string | null }) {
  const holder = useData(api.task(id)).data;
  const other = holder?.goal_id && holder.goal_id !== goalId ? holder.goal_id : null;
  return (
    <>
      <TaskName id={id} size="xs" />
      {other && (
        <>
          {" (goal: "}
          <GoalLink id={other} />
          {")"}
        </>
      )}
    </>
  );
}

// The files two tasks share, each cut to its last two parts with the whole path as its title.
function Files({ paths }: { paths: string[] }) {
  const more = paths.length - SHOWN;
  const named = paths.slice(0, SHOWN).map((p) => <span key={p} title={p}>{p.split("/").slice(-2).join("/")}</span>);
  return <>{more > 0 ? <>{named.flatMap((n, i) => (i ? [", ", n] : [n]))} and {more} more</> : joined(named)}</>;
}

// A wait for the files other tasks are changing: who holds them, in which goal, and which files both change.
export function HolderLine({ held, goalId }: { held: Pick<TaskHold, "detail">; goalId?: string | null }) {
  const detail = held.detail ?? {};
  const holders = (detail.holders as string[] | undefined) ?? [];
  const held_paths = detail.held_paths as string[] | undefined;
  const paths = held_paths?.length ? held_paths : ((detail.paths as string[] | undefined) ?? []);
  return (
    <Text size="xs" c="dimmed" component="div" data-testid="holder-line">
      Waiting for {joined(holders.map((id) => <TaskAndGoal key={id} id={id} goalId={goalId} />))} to finish.
      {paths.length > 0 && (
        <>
          {" "}{holders.length === 1 ? "Both change" : "They all change"} <Files paths={paths} />.
        </>
      )}
    </Text>
  );
}
