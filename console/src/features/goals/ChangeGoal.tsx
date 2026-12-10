// Created by the meta-harness in run t-6d2de2062421:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { useState } from "react";
import { Button, Group, Modal, SegmentedControl, Stack, Text, Textarea } from "@mantine/core";
import { IconListCheck } from "@tabler/icons-react";
import { api, type Goal, type IssueLink } from "../../api";
import { errorText } from "../../components/ReadFailed";
import { reloadNeeds } from "../overview/needsYou";
import { speaking } from "../speech/SpeakButton";
import { notMoved } from "../../client";
import { notMovedSend } from "../../action";

// The most a described change may hold, as the planner takes it (planner/goal_changes.py MAX_TEXT).
const MAX_TEXT = 4000;
const ADD = "Add issues";
const DESCRIBE = "Describe a change";

// What the button says it may spend, worded as Plan again words a limit: "$4", or "$4.50".
function dollars(amount: string): string {
  const n = Number(amount);
  return `$${Number.isInteger(n) ? n : n.toFixed(2)}`;
}

// The goal page's one way to change a goal that has not ended: pick issues by hand, or describe a change in words
// for the planner. It offers no epic, specification, repos or autonomy: those are set when the goal is made.
// onAddIssues: opens the issue picker. onSaved: given the goal as it is with the change saved.
export function ChangeGoal({ goalId, onAddIssues, onSaved }: { goalId: string; onAddIssues: () => void; onSaved: (goal: Goal & { issues: IssueLink[] }) => void }) {
  const [opened, setOpened] = useState(false);
  const [mode, setMode] = useState(ADD);
  const [text, setText] = useState("");
  const [limit, setLimit] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  function open() {
    setOpened(true);
    setError(null);
    // The limit is only for the button's words: a failed read leaves them plain.
    notMoved(api.goalPlan(goalId)).then((plan) => setLimit(plan.planning_usd ?? null), () => setLimit(null));
  }

  async function send() {
    setBusy(true);
    setError(null);
    try {
      const saved = await notMovedSend(api.changeGoal(goalId, text.trim()));
      setOpened(false);
      setText("");
      onSaved(saved);
      void reloadNeeds();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <Button variant="default" leftSection={<IconListCheck size={16} />} onClick={open}>Change goal</Button>
      <Modal opened={opened} onClose={() => setOpened(false)} title="Change goal" data-testid="change-goal">
        <Stack gap="md">
          <SegmentedControl fullWidth value={mode} onChange={setMode} data={[ADD, DESCRIBE]} aria-label="How to change the goal" />
          {mode === ADD ? (
            <>
              <Text size="sm">Choose issues from the goal's repos to add to it.</Text>
              <Group justify="flex-end">
                <Button variant="default" onClick={() => setOpened(false)}>Cancel</Button>
                <Button onClick={() => { setOpened(false); onAddIssues(); }}>Choose issues</Button>
              </Group>
            </>
          ) : (
            <>
              <Textarea
                label="What should change"
                placeholder="Say what the goal should do differently"
                description={`${text.length} of ${MAX_TEXT} characters`}
                maxLength={MAX_TEXT}
                autosize
                minRows={4}
                value={text}
                onChange={(e) => setText(e.currentTarget.value)}
                {...speaking(text, setText)}
              />
              {error && <Text size="sm" c="red" role="alert">{error}</Text>}
              <Group justify="flex-end">
                <Button variant="default" onClick={() => setOpened(false)}>Cancel</Button>
                <Button loading={busy} disabled={!text.trim()} onClick={() => void send()}>
                  {limit ? `Plan the change (up to ${dollars(limit)})` : "Plan the change"}
                </Button>
              </Group>
            </>
          )}
        </Stack>
      </Modal>
    </>
  );
}
