import { useState } from "react";
import { Anchor, Button, Group, Modal, Stack, Text, TextInput } from "@mantine/core";
import { Link } from "react-router-dom";
import { useAction, type Run } from "../../action";
import { api } from "../../api";
import { ActionButton } from "../../components/ActionButton";
import { Said } from "../../components/Said";
import { TicketText } from "../../components/TicketText";
import { AwayNeedButton } from "../goals/needActions";
import type { SuggestedAction, WorkAnswer } from "./api";

const OPENS = { plan: "Open the plan", goal: "Open the goal", next_steps: "See what's left" };

function Suggested({ actions, onDone }: { actions: SuggestedAction[]; onDone: () => void }) {
  if (!actions.length) return null;
  return (
    <Stack gap={6} mt="xs" data-testid="answer-actions">
      {actions.map((step, i) => (
        <Group key={i} gap="sm" wrap="wrap" data-testid="answer-action">
          <Anchor component={Link} to={`/goals/${step.goal_id}`} size="sm">{step.goal}</Anchor>
          {step.action === "open_goal" ? (
            <Button size="xs" variant="default" component={Link} to={`/goals/${step.goal_id}`}>{OPENS[step.says ?? "goal"]}</Button>
          ) : (
            <AwayNeedButton need={{ ...step, action: step.action }} onDone={onDone} />
          )}
        </Group>
      ))}
    </Stack>
  );
}

// Only an explicit question calls the planner. An answer never supplies a status to the page.
export function AskWork() {
  const [opened, setOpened] = useState(false);
  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState<WorkAnswer | null>(null);
  const asking = useAction();

  const ask = async (run: Run) => {
    setAnswer(null);
    setAnswer(await run(api.overviewAsk(question.trim())));
  };

  return (
    <>
      <Button variant="default" size="xs" onClick={() => setOpened(true)}>Ask about work</Button>
      <Modal opened={opened} onClose={() => setOpened(false)} title="Ask about work" size="lg">
        <Stack gap="xs">
          <form onSubmit={(e) => { e.preventDefault(); if (question.trim()) void asking.act(ask); }}>
            <Group gap="xs" align="flex-start" wrap="nowrap">
              <TextInput data-autofocus style={{ flex: 1 }} aria-label="Ask a question about the goals and tasks" placeholder="Ask a question about the goals and tasks" value={question}
                onChange={(e) => setQuestion(e.currentTarget.value)} maxLength={2000} readOnly={asking.busy} />
              <ActionButton action={asking} run={ask} doing="Asking…" disabled={!question.trim()}>Ask</ActionButton>
            </Group>
          </form>
          {answer && (
            <div data-testid="work-answer">
              {answer.said ? <Said served={answer.said} /> : <Text size="sm"><TicketText>{answer.answer}</TicketText></Text>}
              {!answer.in_record && <Text size="xs" c="dimmed">Muxxy's records do not have the answer.</Text>}
              <Suggested actions={answer.actions ?? []} onDone={() => setAnswer(null)} />
            </div>
          )}
        </Stack>
      </Modal>
    </>
  );
}
