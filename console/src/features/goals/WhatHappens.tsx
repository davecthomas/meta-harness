// Created by the meta-harness in run t-a25650f6ffbe:run-5 on harness:pi-careful/claude:claude-opus-5-5.

import { useState } from "react";
import { Checkbox, Group, Loader, Paper, Radio, Stack, Text, Title } from "@mantine/core";
import { api } from "../../api";
import { ErrorAlert } from "../../components/ui";
import { useData, type Data } from "../../data";
import { say } from "../../said";
import { approvesItself, type Autonomy } from "./autonomy";
import type { ChangePreview, GoalChange } from "./api";
import { Notice } from "../../components/Notice";

// What happens to the started tasks in a removed repo: canceled with their pull requests closed, or left to finish.
export type RunningChoice = "cancel" | "finish";

// The preview of a change and what the person chose in it. The Change goal page holds it, and its Save button
// and request read it.
export interface WhatHappensState {
  preview: Data<ChangePreview>;
  // Whether the answer shown is for an earlier form: the read for the form as it is now has not answered yet.
  pending: boolean;
  running: RunningChoice | null;
  setRunning: (choice: RunningChoice) => void;
  closeIssues: boolean;
  setCloseIssues: (close: boolean) => void;
  // Save waits until the preview of the form as it is now is read, until the person chooses what happens to the
  // running tasks, and while the save would be refused.
  saveWaits: boolean;
}

// Reads what saving `change` would do, keeping the last answer on screen while a new one is read. A null change
// (the form holds the goal as it is) reads nothing. Neither running choice is made at first, and the goal's own
// issues are closed unless the person unticks the box. A running choice holds only for the tasks it was made for:
// when the running tasks change, the person chooses again.
export function useWhatHappens(goalId: string, change: GoalChange | null): WhatHappensState {
  const read = change ? api.goalChange(goalId, change) : null;
  const preview = useData(read, { keep: true });
  // The same read without keeping: it has data only once the path for the form as it is now has answered.
  const current = useData(read);
  const pending = read !== null && current.data === null;
  const shown = preview.data;
  const tasks = shown ? shown.running.map((task) => task.task_id).sort().join(" ") : "";
  const [picked, setPicked] = useState<{ tasks: string; choice: RunningChoice | null }>({ tasks, choice: null });
  if (picked.tasks !== tasks) setPicked({ tasks, choice: null });
  const running = picked.tasks === tasks ? picked.choice : null;
  const setRunning = (choice: RunningChoice) => setPicked({ tasks, choice });
  const [closeIssues, setCloseIssues] = useState(true);
  const saveWaits = pending || !shown || (shown.running.length > 0 && running === null) || shown.refused.length > 0;
  return { preview, pending, running, setRunning, closeIssues, setCloseIssues, saveWaits };
}

// "a", "a and b", "a, b and c".
function names(list: string[]): string {
  return list.length > 1 ? `${list.slice(0, -1).join(", ")} and ${list[list.length - 1]}` : (list[0] ?? "");
}

const reposOf = (rows: { repo: string }[]): string => names([...new Set(rows.map((row) => row.repo))]);

// The sentence for what the save does to the plan. repos: the goal's repos after the change.
export function planSentence(preview: ChangePreview, repos: string[], autonomy: Autonomy): string {
  if (preview.plan === "waits") return "Muxxy is drafting a plan now. It plans your change after that.";
  if (preview.plan === "kept") return preview.why ?? "";
  if (preview.plan === "none") return "Muxxy saves the change and doesn't plan the goal again.";
  const moved = preview.removed.length > 0 || preview.added.length > 0;
  const plans = moved ? `Muxxy plans the goal again for ${names(repos)}.` : "Muxxy plans the goal again with your change.";
  return `${plans} ${approvesItself(autonomy) ? "Muxxy approves the new plan itself." : "You approve the new plan before any task runs."}`;
}

// The "What happens when you save" box on the Change goal page: the tasks running in a removed repo with the
// choice of what happens to them, the issues there that leave the goal, and what happens to the plan.
// repos: the goal's repos after the change. tracker: the name of the goal's issue tracker.
export function WhatHappens({ state, repos, autonomy, tracker }: { state: WhatHappensState; repos: string[]; autonomy: Autonomy; tracker: string }) {
  const { preview, pending, running, setRunning, closeIssues, setCloseIssues } = state;
  const shown = preview.data;
  return (
    <Paper withBorder p="md" maw={960} data-testid="what-happens">
      <Title order={2} size="h4" mb="sm">What happens when you save</Title>
      {shown ? (
        <Stack gap="sm" aria-busy={pending}>
          {pending && (
            <Group gap="xs" data-testid="what-happens-updating">
              <Loader size="xs" />
              <Text size="sm" c="dimmed">Checking your latest change. The text below is from before it.</Text>
            </Group>
          )}
          {shown.running.length > 0 && <Running preview={shown} choice={running} onChoose={setRunning} autonomy={autonomy} />}
          {(shown.dropped?.length ?? 0) > 0 && <Dropped preview={shown} />}
          {shown.not_started.length > 0 && <NotStarted preview={shown} close={closeIssues} onClose={setCloseIssues} tracker={tracker} />}
          <Text size="sm" data-testid="plan-sentence">{planSentence(shown, repos, autonomy)}</Text>
        </Stack>
      ) : preview.error ? null : (
        <Loader size="sm" aria-label="Reading what the save would do" />
      )}
      {preview.error && <ErrorAlert error={preview.error} more={preview.more} next="Check your connection, then reload the page." />}
    </Paper>
  );
}

function Running({ preview, choice, onChoose, autonomy }: { preview: ChangePreview; choice: RunningChoice | null; onChoose: (choice: RunningChoice) => void; autonomy: Autonomy }) {
  const tasks = preview.running;
  const where = reposOf(tasks);
  // A task parked on an open pull request is looked at again once the new plan is approved.
  const waitsOnPull = preview.plan === "now" && tasks.some((task) => task.status === "ready" || task.status === "review_unresolved");
  const again = approvesItself(autonomy)
    ? "Muxxy looks at their pull requests again after it approves the new plan."
    : "Muxxy looks at their pull requests again after you approve the new plan.";
  return (
    <Radio.Group
      value={choice}
      onChange={(value) => onChoose(value as RunningChoice)}
      label={tasks.length === 1 ? `1 task is running in ${where}.` : `${tasks.length} tasks are running in ${where}.`}
      data-testid="running-tasks"
    >
      <Stack gap="xs" mt="xs">
        <Radio value="cancel" label="Cancel them and close their pull requests" />
        <Radio value="finish" label={`Let them finish in ${where}`} description={waitsOnPull ? again : undefined} />
      </Stack>
    </Radio.Group>
  );
}

// The issues the change takes out of the goal, each with what that does to its task.
function Dropped({ preview }: { preview: ChangePreview }) {
  return (
    <Stack gap={4} data-testid="dropped">
      {(preview.dropped ?? []).map((issue) => (
        <Text key={issue.ref} size="sm">{`${issue.ref.replace(/^github:/, "")} leaves the goal. ${issue.text}`}</Text>
      ))}
    </Stack>
  );
}

function NotStarted({ preview, close, onClose, tracker }: { preview: ChangePreview; close: boolean; onClose: (close: boolean) => void; tracker: string }) {
  const issues = preview.not_started;
  const one = issues.length === 1;
  const created = issues.filter((issue) => issue.created).length;
  const before = issues.length - created;
  const where = reposOf(issues);
  return (
    <Stack gap={6} data-testid="not-started">
      <Text size="sm">{one ? `1 issue in ${where} has not started. It leaves the goal.` : `${issues.length} issues in ${where} have not started. They leave the goal.`}</Text>
      {created > 0 && <Checkbox checked={close} onChange={(e) => onClose(e.currentTarget.checked)} label={`Close ${one ? "it" : "them"} in ${tracker} as not planned`} />}
      {created > 0 && before > 0 && (
        <Text size="sm" c="dimmed">{before === 1 ? "1 of them existed before the goal, so it stays open." : `${before} of them existed before the goal, so they stay open.`}</Text>
      )}
    </Stack>
  );
}

// Each reason the save would be refused, shown where the Save button sits.
export function Refused({ reasons }: { reasons: string[] | undefined }) {
  if (!reasons?.length) return null;
  return (
    <Notice tone="error" data-testid="save-refused" maw={960} action={{ none: "beside" }}>
      <Stack gap={4}>
        {reasons.map((reason) => (
          <Text key={reason} size="sm">{say(reason)}</Text>
        ))}
      </Stack>
    </Notice>
  );
}
