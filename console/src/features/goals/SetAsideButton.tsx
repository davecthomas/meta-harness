// Created by the meta-harness in run t-1b6f95b4bbc5:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { Button, Stack } from "@mantine/core";
import { refLabel, type IssueProgress } from "../../api";
import { buttonLabel, described } from "../../commands";
import { ISSUE } from "./issueCommands";
import { useAction } from "../../action";
import { Notice } from "../../components/Notice";

// The button a set-aside issue offers, as the planner names it from why the issue was set aside
// (planner/actions.py). It shows nothing when the planner offers none. onDone runs once the send is answered.
export function SetAsideButton({ goalId, issue, onDone }: { goalId: string; issue: IssueProgress; onDone: () => void }) {
  const action = useAction();
  if (!issue.set_aside || !issue.set_aside_retry) return null;
  const label = issue.set_aside_button || buttonLabel(ISSUE.run_set_aside);
  const name = issue.title || refLabel(issue.ref);
  return (
    <Stack gap={4} align="flex-start">
      {/* flexShrink 0: a row's text wraps and the button keeps its whole label. */}
      <Button
        size="xs"
        variant="default"
        aria-label={`${label}: ${name}`}
        style={{ flexShrink: 0 }}
        loading={action.busy}
        onClick={() => void action.act(async (run) => {
          await run(described(ISSUE.run_set_aside, { goal: goalId, issue: issue.ref }));
          onDone();
        })}
      >
        {label}
      </Button>
      {action.failed && <Notice tone="error" action={{ none: "beside" }}>{action.failed.said} {action.failed.next}</Notice>}
    </Stack>
  );
}
