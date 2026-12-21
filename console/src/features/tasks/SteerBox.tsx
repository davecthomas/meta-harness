import { speaking } from "../speech/SpeakButton";
import { TicketText } from "../../components/TicketText";
import { useState } from "react";
import { Group, Paper, Stack, Text, Textarea } from "@mantine/core";
import { IconPlayerStop, IconSend } from "@tabler/icons-react";
import { notifications } from "@mantine/notifications";
import type { MhEvent } from "../../api";
import { buttonLabel, described } from "../../commands";
import { AiTyping } from "../../components/AiWriting";
import { SubTitle } from "../../components/ui";
import { ActionButton } from "../../components/ActionButton";
import type { Run } from "../../action";
import { runsGoing } from "./runsGoing";
import { TASK } from "./taskCommands";

// The kinds of run a message steers: the coding run and a fix run, whose agent does the task's work. A review's
// agent does not, so a message sent to it would not change the work.
const STEERED = ["task", "fix"];

// Whether a message can steer the task now: a coding or fix run of it is going. The one answer to that on the
// task's page: the Steer box and the line said between runs both ask it.
export function steerable(events: MhEvent[]): boolean {
  return runsGoing(events).some((run) => STEERED.includes(run.kind));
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
// While no coding or fix run is going (steerable), the same box asks Muxxy about the task instead.
export function SteerBox({ taskId, events }: { taskId: string; events: MhEvent[] }) {
  return steerable(events) ? <Steering taskId={taskId} events={events} /> : <AskMuxxy taskId={taskId} />;
}

// Asks Muxxy a question about a task between its runs. It answers from the task's record: its issue, its runs
// and its pull request. The question shows under the typing marker until the answer comes. Ask is busy until then;
// a failure shows beside it and puts the question back in the box.
function AskMuxxy({ taskId }: { taskId: string }) {
  const [text, setText] = useState("");
  const [asked, setAsked] = useState<{ question: string; answer: string | null } | null>(null);

  async function ask(run: Run) {
    const question = text.trim();
    setAsked({ question, answer: null });
    setText("");
    try {
      const reply = await run(described(TASK.ask, { task: taskId, words: question }));
      setAsked({ question, answer: reply.answer });
    } catch (err) {
      setAsked(null);
      setText(question);
      throw err;
    }
  }

  return (
    <Paper withBorder p="sm" mb="md">
      <Stack gap="xs">
        <SubTitle>Ask Muxxy about this task</SubTitle>
        {asked && (
          <Stack gap={4} data-testid="ask-asked">
            <Text size="sm"><TicketText>{asked.question}</TicketText></Text>
            {asked.answer === null ? <AiTyping>Muxxy is writing the answer</AiTyping> : <Text size="sm" data-testid="ask-answer"><TicketText>{asked.answer}</TicketText></Text>}
          </Stack>
        )}
        <Textarea aria-label="Question about the task" placeholder="Ask what the task is doing or waiting for" autosize minRows={2} value={text} onChange={(e) => setText(e.currentTarget.value)} {...speaking(text, setText)} />
        <Group>
          <ActionButton size="xs" leftSection={<IconSend size={14} />} disabled={!text.trim() || asked?.answer === null} doing="Asking…" run={ask}>{buttonLabel(TASK.ask)}</ActionButton>
        </Group>
      </Stack>
    </Paper>
  );
}

// The task's command for each way to steer (taskCommands.ts).
const STEERS = { next_turn: TASK.tell, after_stop: TASK.tell_at_stop, stop: TASK.stop_after_turn };

// Each button is busy from the press until the message is recorded, with a failure beside it (action.ts).
function Steering({ taskId, events }: { taskId: string; events: MhEvent[] }) {
  const [text, setText] = useState("");
  const [sent, setSent] = useState<{ text: string; after: number } | null>(null);

  const send = (when: "next_turn" | "after_stop" | "stop") => async (run: Run) => {
    await run(described(STEERS[when], { task: taskId, words: text.trim() }));
    notifications.show({
      color: "teal",
      title: when === "stop" ? "Stopping after this turn" : "Message sent",
      message: when === "stop" ? "The run ends after this turn and keeps its work." : when === "next_turn" ? "The agent reads it at its next turn." : "The agent gets it when it would otherwise stop.",
    });
    if (when === "next_turn") setSent({ text: text.trim(), after: Math.max(0, ...events.map((e) => e.position)) });
    if (when !== "stop") setText("");
  };

  const answer = sent ? answerTo(events, sent.text, sent.after) : null;

  return (
    <Paper withBorder p="sm" mb="md">
      <Stack gap="xs">
        <SubTitle>Steer the run</SubTitle>
        {sent && (
          <Stack gap={4} data-testid="steer-sent">
            <Text size="sm">{sent.text}</Text>
            {answer === null ? <AiTyping>The agent answers at its next turn</AiTyping> : <Text size="sm" data-testid="steer-answer">{answer}</Text>}
          </Stack>
        )}
        <Textarea aria-label="Message to the agent" placeholder="A message for the agent" autosize minRows={2} value={text} onChange={(e) => setText(e.currentTarget.value)} {...speaking(text, setText)} />
        <Group justify="space-between">
          <Group gap="xs">
            <ActionButton size="xs" leftSection={<IconSend size={14} />} disabled={!text.trim()} doing="Sending…" run={send("next_turn")}>{buttonLabel(TASK.tell)}</ActionButton>
            <ActionButton size="xs" variant="default" disabled={!text.trim()} doing="Sending…" run={send("after_stop")}>{buttonLabel(TASK.tell_at_stop)}</ActionButton>
          </Group>
          <ActionButton size="xs" color="orange" variant="light" leftSection={<IconPlayerStop size={14} />} doing="Stopping…" run={send("stop")}>
            {buttonLabel(TASK.stop_after_turn)}
          </ActionButton>
        </Group>
      </Stack>
    </Paper>
  );
}
