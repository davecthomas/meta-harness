// Created by the meta-harness in run t-a25650f6ffbe:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { Alert, Checkbox, Paper, Radio, Stack, Text } from "@mantine/core";
import type { ChangePreview } from "./api";
import { approvesItself, type Autonomy } from "./autonomy";

// What a person chose about the tasks already running in a removed repo. Null until they choose.
export type RunningChoice = "cancel" | "finish" | null;

const names = (list: string[]): string => [...new Set(list)].join(", ");
const PARKED: Record<string, true> = { ready: true, review_unresolved: true };

// Whether Save must wait: a reason refuses the save, or started tasks need a choice first.
export function mustWait(preview: ChangePreview | null, running: RunningChoice): boolean {
  if (!preview) return true;
  return preview.refused.length > 0 || (preview.running.length > 0 && running === null);
}

interface Props {
  preview: ChangePreview;
  // Whether the change adds or removes a repo.
  reposChanged: boolean;
  // The goal's repos after the change.
  repos: string[];
  autonomy: Autonomy;
  // The tracker's name, for the close choice.
  tracker: string;
  running: RunningChoice;
  onRunning: (choice: RunningChoice) => void;
  close: boolean;
  onClose: (close: boolean) => void;
}

function planSaid(p: Props): string {
  const { preview } = p;
  if (preview.plan === "now") {
    const again = p.reposChanged ? `Muxxy plans the goal again for ${names(p.repos)}.` : "Muxxy plans the goal again with your change.";
    return `${again} ${approvesItself(p.autonomy) ? "Muxxy approves the new plan itself." : "You approve the new plan before any task runs."}`;
  }
  if (preview.plan === "waits") return "Muxxy is drafting a plan now. It plans your change after that.";
  if (preview.plan === "kept") return preview.why ?? "";
  return "Muxxy saves the change and doesn't plan the goal again.";
}

// The box under the steps on the Change goal page: what saving does to started tasks, issues and the plan. The
// refusals sit last, where the Save button will be.
export function WhatHappens(p: Props) {
  const { preview } = p;
  const where = names(preview.running.map((t) => t.repo));
  const count = preview.running.length;
  const parked = preview.running.some((t) => t.status in PARKED);
  const left = preview.not_started;
  const made = left.filter((i) => i.created).length;
  const stay = left.length - made;
  const leftIn = names(left.map((i) => i.repo));
  return (
    <Paper withBorder p="md" maw={960} data-testid="what-happens" data-save-waits={mustWait(preview, p.running)}>
      <Stack gap="sm">
        <Text fw={600}>What happens when you save</Text>
        {count > 0 && (
          <Stack gap={6} data-testid="happens-running">
            <Text size="sm">{count === 1 ? `1 task is running in ${where}.` : `${count} tasks are running in ${where}.`}</Text>
            <Radio.Group value={p.running ?? ""} onChange={(v) => p.onRunning(v === "cancel" || v === "finish" ? v : null)} aria-label="What happens to the running tasks">
              <Stack gap={4}>
                <Radio value="cancel" label="Cancel them and close their pull requests" />
                <Radio value="finish" label={`Let them finish in ${where}`} />
              </Stack>
            </Radio.Group>
            {p.running === "finish" && preview.plan === "now" && parked && (
              <Text size="sm" c="dimmed">Muxxy looks at their pull requests again after you approve the new plan.</Text>
            )}
          </Stack>
        )}
        {left.length > 0 && (
          <Stack gap={6} data-testid="happens-not-started">
            <Text size="sm">{`${left.length} ${left.length === 1 ? "issue" : "issues"} in ${leftIn} ${left.length === 1 ? "has" : "have"} not started. ${left.length === 1 ? "It leaves" : "They leave"} the goal.`}</Text>
            {made > 0 && <Checkbox checked={p.close} onChange={(e) => p.onClose(e.currentTarget.checked)} label={`Close them in ${p.tracker} as not planned`} />}
            {made > 0 && stay > 0 && <Text size="sm" c="dimmed">{`${stay} of them existed before the goal, so they stay open.`}</Text>}
          </Stack>
        )}
        <Text size="sm" data-testid="happens-plan">{planSaid(p)}</Text>
        {preview.refused.map((why) => (
          <Alert key={why} color="red" data-testid="happens-refused">{why}</Alert>
        ))}
      </Stack>
    </Paper>
  );
}
