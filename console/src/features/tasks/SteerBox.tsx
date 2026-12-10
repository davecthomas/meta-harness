import { speaking } from "../speech/SpeakButton";
import { errorText } from "../../components/ReadFailed";
import { useState } from "react";
import { Button, Group, Paper, Stack, Text, Textarea } from "@mantine/core";
import { IconPlayerStop, IconSend } from "@tabler/icons-react";
import { notifications } from "@mantine/notifications";
import { api, type MhEvent } from "../../api";
import { AiTyping } from "../../components/AiWriting";
import { ErrorAlert, SubTitle } from "../../components/ui";
import { notMovedSend } from "../../action";

// Whether an agent run is going: the newest run_prompt has no attempt_finished after it.
export function runInProgress(events: MhEvent[]): boolean {
  let prompt = -1;
  let finished = -1;
  for (const e of events) {
    if (e.event_type === "run_prompt") prompt = Math.max(prompt, e.position);
    else if (e.event_type === "attempt_finished") finished = Math.max(finished, e.position);
  }
  return prompt >= 0 && finished < prompt;
}

// The agent's answer to a sent message: the first turn_finished with text after the message's event.
function answerTo(events: MhEvent[], text: string, after: number): string | null {
  const sent = events.find((e) => e.event_type === "operator_message" && e.position > after && e.payload?.text === text);
  if (!sent) return null;
  const turn = events.find((e) => e.event_type === "turn_finished" && e.position > sent.position && e.payload?.text);
  return turn ? String(turn.payload.text) : null;
}

// Steer a running task: a message the agent reads at its next turn, or one it gets when it would stop, or stop
// the run after the turn in progress, keeping its work. Each is recorded with the operator as actor.
// Between runs the same box asks Muxxy about the task instead.
export function SteerBox({ taskId, events, between = false }: { taskId: string; events: MhEvent[]; between?: boolean }) {
  return between ? <AskMuxxy taskId={taskId} /> : <Steering taskId={taskId} events={events} />;
}

// Asks Muxxy a question about a task between its runs. It answers from the task's record: its issue, its runs
// and its pull request. The question shows under the typing marker until the answer comes.
function AskMuxxy({ taskId }: { taskId: string }) {
  const [text, setText] = useState("");
  const [asked, setAsked] = useState<{ question: string; answer: string | null } | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function ask() {
    const question = text.trim();
    setError(null);
    setAsked({ question, answer: null });
    setText("");
    try {
      const reply = await notMovedSend(api.askTask(taskId, question));
      setAsked({ question, answer: reply.answer });
    } catch (err) {
      setAsked(null);
      setText(question);
      setError(errorText(err));
    }
  }

  return (
    <Paper withBorder p="sm" mb="md">
      <Stack gap="xs">
        <SubTitle>Ask Muxxy about this task</SubTitle>
        <ErrorAlert error={error} />
        {asked && (
          <Stack gap={4} data-testid="ask-asked">
            <Text size="sm">{asked.question}</Text>
            {asked.answer === null ? <AiTyping>Muxxy is writing the answer</AiTyping> : <Text size="sm" data-testid="ask-answer">{asked.answer}</Text>}
          </Stack>
        )}
        <Textarea aria-label="Question about the task" placeholder="Ask what the task is doing or waiting for" autosize minRows={2} value={text} onChange={(e) => setText(e.currentTarget.value)} {...speaking(text, setText)} />
        <Group>
          <Button size="xs" leftSection={<IconSend size={14} />} disabled={!text.trim() || asked?.answer === null} onClick={() => void ask()}>Ask</Button>
        </Group>
      </Stack>
    </Paper>
  );
}

function Steering({ taskId, events }: { taskId: string; events: MhEvent[] }) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [sent, setSent] = useState<{ text: string; after: number } | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function send(when: "next_turn" | "after_stop" | "stop") {
    setBusy(when);
    setError(null);
    try {
      await notMovedSend(api.messageTask(taskId, when === "stop" ? "" : text.trim(), when));
      notifications.show({
        color: "teal",
        title: when === "stop" ? "Stopping after this turn" : "Message sent",
        message: when === "stop" ? "The run ends after this turn and keeps its work." : when === "next_turn" ? "The agent reads it at its next turn." : "The agent gets it when it would otherwise stop.",
      });
      if (when === "next_turn") setSent({ text: text.trim(), after: Math.max(0, ...events.map((e) => e.position)) });
      if (when !== "stop") setText("");
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(null);
    }
  }

  const answer = sent ? answerTo(events, sent.text, sent.after) : null;

  return (
    <Paper withBorder p="sm" mb="md">
      <Stack gap="xs">
        <SubTitle>Steer the run</SubTitle>
        <ErrorAlert error={error} />
        {sent && (
          <Stack gap={4} data-testid="steer-sent">
            <Text size="sm">{sent.text}</Text>
            {answer === null ? <AiTyping>The agent answers at its next turn</AiTyping> : <Text size="sm" data-testid="steer-answer">{answer}</Text>}
          </Stack>
        )}
        <Textarea aria-label="Message to the agent" placeholder="A message for the agent" autosize minRows={2} value={text} onChange={(e) => setText(e.currentTarget.value)} {...speaking(text, setText)} />
        <Group justify="space-between">
          <Group gap="xs">
            <Button size="xs" leftSection={<IconSend size={14} />} disabled={!text.trim()} loading={busy === "next_turn"} onClick={() => void send("next_turn")}>Send</Button>
            <Button size="xs" variant="default" disabled={!text.trim()} loading={busy === "after_stop"} onClick={() => void send("after_stop")}>Send when the agent stops</Button>
          </Group>
          <Button size="xs" color="orange" variant="light" leftSection={<IconPlayerStop size={14} />} loading={busy === "stop"} onClick={() => void send("stop")}>
            Stop after this turn
          </Button>
        </Group>
      </Stack>
    </Paper>
  );
}
