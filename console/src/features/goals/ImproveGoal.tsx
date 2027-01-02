// Created by the meta-harness in run t-46c9a7c1ad78:run-1 on harness:pi-careful/claude:claude-opus-5-5.

import { useAction, type Action, type Failure, type Run } from "../../action";
import { Failed } from "../../components/Failed";
import { useState } from "react";
import { Anchor, Button, Group, List, Stack, Text } from "@mantine/core";
import { IconSparkles } from "@tabler/icons-react";
import { api } from "../../api";
import type { EnrichRequest, GoalProposal } from "./api";
import { SubTitle } from "../../components/ui";
import { Notice } from "../../components/Notice";

// "Improve with AI" beside a goal's description. A model rewrites the statement so it reads one way, and it
// replaces the description at once: the operator asked for it, so there is no proposal to compare and accept.
// What was there is one click away (Undo). The service sends two questions at most, and only what the planner
// cannot settle by reading the repository: they are listed under the field, to be answered in the description
// itself. A failed call leaves the description as it was typed.
//
// useImprove holds the call and what came of it, for the page to give to ImproveGoal, which draws it. The page reads
// `improving` to say inside the field that the model is writing, and New goal gives `ask` and the open questions to a
// spoken conversation too.
export function useImprove({
  statement,
  context,
  onAccept,
  settle,
}: {
  // The description as it is now: what the new one is written from.
  statement: string;
  // What else is known about the goal: its id on a goal's page, or what the New goal form has so far.
  context: Omit<EnrichRequest, "statement">;
  // Takes the new text: fills the form's field, or saves it on the goal. A refusal throws, for this to show.
  onAccept: (statement: string) => Promise<void> | void;
  // Waits for an edit still being saved and gives the description as saved, or nothing if there was none.
  settle?: () => Promise<string | undefined>;
}): Improve {
  const improving = useAction();
  const undoing = useAction();
  // What the model wrote and the description it replaced, until the operator moves on.
  const [done, setDone] = useState<(GoalProposal & { original: string }) | null>(null);

  const ask = () => {
    undoing.clear();
    return improving.outcome(improve);
  };

  async function improve(run: Run) {
    setDone(null);
    const original = (await settle?.()) ?? statement;
    const made = await run(api.enrichGoal({ ...context, statement: original.trim() }));
    await onAccept(made.statement);
    setDone({ ...made, original });
  }

  const undo = (original: string) => {
    improving.clear();
    return undoing.act(async () => {
      await onAccept(original);
      setDone(null);
    });
  };
  return { improving, undoing, done, ask, undo, forget: () => setDone(null) };
}

export interface Improve {
  improving: Action;
  undoing: Action;
  // The last rewrite, with what the description was before it, or null when none stands.
  done: (GoalProposal & { original: string }) | null;
  // Rewrites the description, and resolves why it was not, or null once it is.
  ask: () => Promise<Failure | null>;
  undo: (original: string) => Promise<boolean>;
  // The rewrite no longer stands: the goal starts from something else.
  forget: () => void;
}

// statement: the description as it is now.
export function ImproveGoal({ statement, improve }: { statement: string; improve: Improve }) {
  const { improving, undoing, done, ask, undo } = improve;
  const failed = improving.failed ?? undoing.failed;

  return (
    <Stack gap="xs" data-testid="improve-goal">
      <Group gap="sm">
        <Button
          size="compact-sm"
          variant="light"
          leftSection={<IconSparkles size={14} />}
          loading={improving.busy}
          disabled={!statement.trim()}
          onClick={() => void ask()}
        >
          Improve with AI
        </Button>
        {!statement.trim() && <Text size="xs" c="dimmed">Write a description first, then a model can make it clearer.</Text>}
        {done && (
          <Text size="sm" c="dimmed" data-testid="improve-done">
            Rewritten.{" "}
            <Anchor component="button" type="button" size="sm" disabled={undoing.busy} onClick={() => void undo(done.original)}>Undo</Anchor>
          </Text>
        )}
      </Group>
      {failed && (
        <Notice
          tone="ask"
          title={improving.failed ? "The description was not improved" : "Undo did not put the earlier description back"}
          data-testid="improve-failed"
          action={{
            close: () => {
              improving.clear();
              undoing.clear();
            },
          }}
        >
          <Failed failure={failed} />
        </Notice>
      )}
      {done && done.questions.length > 0 && (
        <Stack gap={4} data-testid="improve-questions">
          <SubTitle>{done.questions.length === 1 ? "Open question" : "Open questions"}</SubTitle>
          <Text size="xs" c="dimmed">{done.questions.length === 1 ? "Answer it in the description." : "Answer these in the description."}</Text>
          <List size="sm" spacing={2}>
            {done.questions.map((q, i) => <List.Item key={i}>{q}</List.Item>)}
          </List>
        </Stack>
      )}
    </Stack>
  );
}
