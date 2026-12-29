import { errorText } from "../../components/ReadFailed";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { Anchor, Button, Group, Loader, Paper, Stack, Text } from "@mantine/core";
import { IconExternalLink } from "@tabler/icons-react";
import { useAction } from "../../action";
import { api, goalLabel, goalStatus, type GoalShown } from "../../api";
import { ActionButton } from "../../components/ActionButton";
import { Failed } from "../../components/Failed";
import { StatusBadge, SubTitle } from "../../components/ui";
import { useLatestAction } from "./useLatestAction";
import { dateTimeWithZone, share } from "../../display";

// The open goals a new goal's description is close to (docs/technical-design.md), so an operator does not
// start the same work twice. The planner compares; this shows the closest few under the description, each with
// what the operator can do about it, and asks one question at save while a row still shows. Nothing here
// blocks a save. Every answer is recorded, which is what the cut-off is set from.

export interface SimilarGoal extends GoalShown {
  goal_id: string;
  title: string;
  since: string;
  // Cosine similarity, 0 to 1.
  score: number;
}

export type SimilarAnswer = "opened" | "not_duplicate" | "same_work" | "different";

// How long after typing stops the description is compared.
export const WAIT_MS = 2000;
// A description shorter than this says too little to compare; the planner holds the same line.
export const MIN_CHARS = 40;

const similar = (score: number) => `${share(score)} similar`;

export interface Similar {
  // The similar goals, for under the description. Null when there is nothing to show.
  panel: ReactNode;
  // The question a save waits on, for beside the Save buttons. Null when nothing is asked.
  question: ReactNode;
  // Called before a save: resolves true when the save may go on. With a row still showing it asks the one
  // question first, in question, and resolves when the operator has answered.
  beforeSave: () => Promise<boolean>;
  // Whether a save made now asks that question before it goes on.
  asksFirst: () => boolean;
  // The question while it is asked, "" while it is not, and the buttons that answer it. goesOn: whether the save that
  // waits goes on once it is pressed.
  asks: string;
  answers: { label: string; press: () => void; goesOn: boolean }[];
  // The goal was saved: what the operator said is recorded with the goal it became.
  saved: (goalId: string) => void;
}

// One goal shown as similar. Opening it is recorded, and the tab opens whether or not the record is saved. Not a
// duplicate takes the row away once it is recorded. An answer that could not be recorded says why under the row.
function SimilarRow({ goal, onNotDuplicate }: { goal: SimilarGoal; onNotDuplicate: () => void }) {
  const opening = useAction();
  return (
    <Stack gap={4} data-testid="similar-goal" aria-busy={opening.busy || undefined}>
      <Group justify="space-between" wrap="wrap" gap="sm">
        <Stack gap={2} style={{ flex: "1 1 260px", minWidth: 0 }}>
          <Text size="sm" fw={500} style={{ overflowWrap: "anywhere" }}>{goal.title}</Text>
          <Group gap="xs">
            <StatusBadge status={goalStatus(goal)} label={goalLabel(goal)} />
            <Text size="xs" c="dimmed">since {dateTimeWithZone(goal.since)} · {similar(goal.score)}</Text>
          </Group>
        </Stack>
        <Group gap="xs">
          <Anchor href={`/goals/${goal.goal_id}`} target="_blank" rel="noreferrer" size="sm" onClick={() => void opening.act((run) => run(api.answerSimilar(goal, "opened")))}>
            Open it
          </Anchor>
          <ActionButton
            size="compact-xs"
            variant="default"
            doing="Saving…"
            run={async (run) => {
              await run(api.answerSimilar(goal, "not_duplicate"));
              onNotDuplicate();
            }}
          >
            Not a duplicate
          </ActionButton>
        </Group>
      </Group>
      {opening.failed && <Failed failure={opening.failed} />}
    </Stack>
  );
}

export function useSimilarGoals(description: string): Similar {
  const [rows, setRows] = useState<SimilarGoal[]>([]);
  const [failed, setFailed] = useState<string | null>(null);
  // The question at save: the row asked about, and whether the operator has said it is the same work.
  const [asking, setAsking] = useState<{ goal: SimilarGoal; same: boolean } | null>(null);
  const answer = useRef<((go: boolean) => void) | null>(null);
  const said = useRef<{ goal: SimilarGoal; answer: SimilarAnswer } | null>(null);
  // The description whose answer is shown.
  const checked = useRef("");
  // The check is sent as the person types, so one may start while an older one is out.
  const { busy: checking, start: check } = useLatestAction();
  // What the operator said at save, recorded without holding the save up.
  const answering = useAction();

  const text = description.trim();
  useEffect(() => {
    if (text.length < MIN_CHARS) {
      setRows([]);
      setFailed(null);
      checked.current = "";
      return;
    }
    if (text === checked.current) return;
    // An answer for words the description no longer holds is dropped.
    let current = true;
    const timer = window.setTimeout(() => {
      check((run) =>
        run(api.similarGoals(text)).then(
          (found) => {
            if (!current) return;
            checked.current = text;
            setRows(Array.isArray(found?.goals) ? found.goals : []);
            setFailed(null);
          },
          (err) => {
            if (!current) return;
            checked.current = text;
            setRows([]);
            setFailed(errorText(err));
          },
        ),
      );
    }, WAIT_MS);
    return () => {
      current = false;
      window.clearTimeout(timer);
    };
  }, [text, check]);

  const asksFirst = useCallback(() => rows.length > 0 && !said.current, [rows]);
  const beforeSave = useCallback(() => {
    if (!asksFirst()) return Promise.resolve(true);
    setAsking({ goal: rows[0], same: false });
    return new Promise<boolean>((resolve) => {
      answer.current = resolve;
    });
  }, [asksFirst, rows]);

  const decide = (go: boolean) => {
    answer.current?.(go);
    answer.current = null;
    if (go) setAsking(null);
  };

  const record = answering.act;
  const saved = useCallback(
    (goalId: string) => {
      // "Different" is recorded once the goal exists, so the answer names it.
      const now = said.current;
      if (now?.answer === "different") void record((run) => run(api.answerSimilar(now.goal, "different", goalId)));
    },
    [record],
  );

  const looking = checking ? (
    <Group gap={6} data-testid="similar-checking">
      <Loader size={12} />
      <Text size="xs" c="dimmed">Looking for similar goals…</Text>
    </Group>
  ) : null;

  // The question at save sits beside the Save buttons (question), since a press waits on it; what is similar
  // sits with the description (panel).
  let panel: ReactNode = null;
  let question: ReactNode = null;
  let asks = "";
  let answers: Similar["answers"] = [];
  if (asking) {
    const { goal, same } = asking;
    asks = `Is this the same work as "${goal.title}"?`;
    answers = same
      ? [{ label: "Create this one anyway", press: () => decide(true), goesOn: true }]
      : [
          {
            label: "Yes, same work",
            press: () => {
              said.current = { goal, answer: "same_work" };
              void record((run) => run(api.answerSimilar(goal, "same_work")));
              setAsking({ goal, same: true });
            },
            goesOn: false,
          },
          {
            label: "No, different",
            press: () => {
              said.current = { goal, answer: "different" };
              decide(true);
            },
            goesOn: true,
          },
        ];
    question = (
      <Paper withBorder p="md" radius="md" data-testid="similar-question" role="group" aria-label="Is this the same work?" aria-busy={answering.busy || undefined}>
        <Stack gap="sm">
          <Group gap={6}>
            <Text size="sm" fw={600}>{asks}</Text>
            {answering.busy && <Loader size={12} aria-label="Saving your answer" />}
          </Group>
          <Group gap="xs">
            {same && (
              <Button size="xs" component="a" href={`/goals/${goal.goal_id}`} target="_blank" rel="noreferrer" rightSection={<IconExternalLink size={14} />}>
                Open that goal
              </Button>
            )}
            {answers.map(({ label, press }) => (
              <Button key={label} size="xs" variant="default" onClick={press}>{label}</Button>
            ))}
          </Group>
          {answering.failed && <Failed failure={answering.failed} />}
        </Stack>
      </Paper>
    );
  }
  if (rows.length && !asking) {
    panel = (
      <Paper withBorder p="md" radius="md" data-testid="similar-goals">
        <Group justify="space-between" gap="xs">
          <SubTitle>Similar goals already open</SubTitle>
          {looking}
        </Group>
        <Stack gap="sm" mt="xs">
          {rows.map((goal) => (
            <SimilarRow key={goal.goal_id} goal={goal} onNotDuplicate={() => setRows((now) => now.filter((row) => row.goal_id !== goal.goal_id))} />
          ))}
        </Stack>
      </Paper>
    );
  } else if (looking && !asking) {
    panel = looking;
  } else if (failed) {
    panel = <Text size="xs" c="dimmed" data-testid="similar-failed">Could not look for similar goals: {failed}. You can still save.</Text>;
  }
  return { panel, question, beforeSave, asksFirst, asks, answers, saved };
}
