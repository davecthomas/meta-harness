import { useEffect, useRef, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { ActionIcon, Box, Button, Group, Loader, Stack, Text } from "@mantine/core";
import { IconExclamationCircle, IconMicrophone, IconVolume, IconX } from "@tabler/icons-react";
import { failureText } from "../../action";
import { api } from "../../api";
import { buttonLabel, type Given } from "../../commands";
import { Failed } from "../../components/Failed";
import { useData } from "../../data";
import { money } from "../../display";
import { NO, YES, type Asked, type Did, type Line, type Shown } from "./conversation";
import { inputsOf } from "./spoken";

// What shows under the Talk button while a conversation is on and after it ends: whose turn it is, what both
// sides said and what Muxxy did, the question Muxxy waits on, what the person can say next, and at the end why it
// ended and what it cost.

// The heading of a question the planner asks on its own, with no console command behind it.
const ASKS = "Muxxy asks";

const WHO: Record<Line["role"], string> = { user: "You", assistant: "Muxxy" };

// Whose turn it is, as an icon and plain words (components/StateLabel.tsx is the same shape, with its own icons).
function Turn({ state }: { state: Shown["state"] }) {
  const [icon, words] =
    state === "opening"
      ? [<Loader key="i" size={14} aria-hidden="true" />, "Connecting"]
      : state === "speaking"
        ? [<IconVolume key="i" size={16} color="var(--mantine-color-violet-6)" aria-hidden="true" />, "Muxxy is speaking"]
        : [<IconMicrophone key="i" size={16} color="var(--mantine-primary-color-filled)" aria-hidden="true" />, "Listening"];
  return (
    <Group gap={6} wrap="nowrap" data-testid="talk-turn" data-state={state}>
      {icon}
      <Text span size="sm" fw={500}>{words}</Text>
    </Group>
  );
}

// The short word that begins a row: who said it, what became of it, or what it names.
function Begins({ children }: { children: ReactNode }) {
  return <Text size="xs" fw={650} c="dimmed" w={48} pt={2} style={{ flexShrink: 0 }}>{children}</Text>;
}

// The title of the goal or the task a command was for, from the row every page shows, "" for neither.
function useTitle({ goal, task }: Given): string {
  const ofGoal = useData(goal ? api.goal(goal) : null).data?.title;
  const ofTask = useData(task ? api.task(task) : null).data?.title;
  return ofTask ?? ofGoal ?? "";
}

// One thing Muxxy did for the person: the command and what it was for, and why when it did not happen. A command
// that opens a page says what it opened, so one that opens a form never reads as the form's work done.
function DidLine({ did }: { did: Did }) {
  const { command, given, doing, failure } = did;
  const title = useTitle(given);
  const opened = !doing && !failure && !command.changes;
  const what = opened ? command.label.replace(/^(?:Open|Show) (.)/, (_, first: string) => first.toUpperCase()) : command.label;
  return (
    <Group gap={8} wrap="nowrap" align="flex-start" data-role="did" data-state={doing ? "doing" : failure ? "failed" : "done"}>
      <Begins>{doing ? <Loader size={12} aria-label="Working" /> : failure ? "Failed" : opened ? "Opened" : "Done"}</Begins>
      <Box style={{ minWidth: 0 }}>
        <Text size="sm" fw={500}>{title ? `${what}: ${title}` : what}</Text>
        {failure && (
          <Group gap={4} wrap="nowrap" align="flex-start">
            <IconExclamationCircle size={16} color="var(--mantine-color-red-7)" aria-hidden="true" style={{ flexShrink: 0, marginTop: 2 }} />
            <Text size="sm">{failureText(failure)}</Text>
          </Group>
        )}
      </Box>
    </Group>
  );
}

// What both sides said, what Muxxy understood and what it did, oldest first, kept scrolled to the newest. It is in no live region:
// Muxxy says its words aloud, and a screen reader reading them too would talk over it.
function Words({ words }: { words: Shown["words"] }) {
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [words]);
  return (
    // The keyboard reaches the box, so it can be scrolled with no mouse.
    <Stack ref={box} tabIndex={0} role="group" aria-label="What was said" gap={6} mah={230} p="xs" style={{ overflowY: "auto", border: "1px solid var(--mantine-color-default-border)", borderRadius: "var(--mantine-radius-sm)" }} data-testid="talk-words">
      {words.map((line, at) =>
        line.role === "did" ? (
          <DidLine key={at} did={line} />
        ) : line.role === "understood" ? (
          <Text key={at} size="xs" c="dimmed" pl={56} data-role="understood" style={{ overflowWrap: "anywhere" }}>{line.says}</Text>
        ) : (
          <Group key={at} gap={8} wrap="nowrap" align="flex-start" data-role={line.role}>
            <Begins>{WHO[line.role]}</Begins>
            <Text size="sm" c={line.final ? undefined : "dimmed"}>{line.text}</Text>
          </Group>
        ),
      )}
    </Stack>
  );
}

// Muxxy's question about a command: what will happen, what it is for, and the amount or the words it was given, with
// the words its button asks with. The two buttons answer as the person's own yes and no would. It is in no live
// region: Muxxy asks it aloud.
function Question({ asked, say }: { asked: Asked; say: (words: string) => void }) {
  const { command, given, about, says } = asked;
  // The answer pressed. A second press would answer whatever Muxxy asks next, so both buttons wait until Muxxy takes
  // the question off.
  const [pressed, setPressed] = useState("");
  const rows: [string, string[]][] = [];
  if (about) rows.push([typeof given.task === "string" && given.task ? "Task" : "Goal", [about]]);
  rows.push(...inputsOf(given));
  const press = (answer: string) => {
    setPressed(answer);
    say(answer);
  };
  return (
    <Stack gap={8} p="xs" role="group" aria-label={command?.label ?? ASKS} style={{ border: "1px solid var(--mantine-primary-color-filled)", borderRadius: "var(--mantine-radius-sm)" }} data-testid="talk-question">
      <Text size="sm" fw={650}>{command?.label ?? ASKS}</Text>
      {rows.length > 0 && (
        <Stack gap={4} mah={140} style={{ overflowY: "auto" }}>
          {rows.map(([name, value]) => (
            <Group key={name} gap={8} wrap="nowrap" align="flex-start">
              <Begins>{name}</Begins>
              <Stack gap={2}>{value.map((line, at) => <Text key={at} size="sm" style={{ overflowWrap: "anywhere" }}>{line}</Text>)}</Stack>
            </Group>
          ))}
        </Stack>
      )}
      <Text size="sm">{command ? (command.asks?.says ?? command.says) : says}</Text>
      <Group gap="xs">
        <Button size="compact-sm" loading={pressed === YES} disabled={pressed === NO} onClick={() => press(YES)}>{command ? (command.asks?.confirm ?? buttonLabel(command)) : YES}</Button>
        <Button size="compact-sm" variant="default" loading={pressed === NO} disabled={pressed === YES} onClick={() => press(NO)}>{NO}</Button>
      </Group>
    </Stack>
  );
}

// Why there is no conversation now: the planner's own sentence with what it cost, a failure with what to do
// next, or what keeps this person from talking with the page that turns it on.
function Over({ talk, close }: { talk: Shown; close: () => void }) {
  if (talk.failed) return <Failed failure={talk.failed} />;
  if (talk.barred) {
    const { said, fix } = talk.barred;
    return (
      <Stack gap={6} align="flex-start">
        <Text size="sm" role="status" data-testid="talk-barred">{said}</Text>
        {fix && <Button component={Link} to={fix.to} size="compact-sm" variant="default" onClick={close} data-testid="talk-fix">{fix.label}</Button>}
      </Stack>
    );
  }
  if (talk.ended) {
    const cost = Number(talk.ended.usd) > 0 ? ` It cost ${money(talk.ended.usd)}.` : "";
    return <Text size="sm" role="status" data-testid="talk-ended">{talk.ended.says}{cost}</Text>;
  }
  // The person ended it, and the planner's last frame, with the cost, is on its way.
  return (
    <Group gap={6} wrap="nowrap" data-testid="talk-ending">
      <Loader size={14} aria-hidden="true" />
      <Text size="sm">Ending the conversation</Text>
    </Group>
  );
}

// say: says the words for the person, as speaking them does. close: closes the panel, once nothing is on.
export function TalkPanel({ talk, say, close }: { talk: Shown; say: (words: string) => void; close: () => void }) {
  const over = talk.state === "ended";
  return (
    <Stack gap="sm" data-testid="talk-panel">
      <Group justify="space-between" align="flex-start" wrap="nowrap" gap="sm">
        <Box style={{ minWidth: 0 }}>{over ? <Over talk={talk} close={close} /> : <Turn state={talk.state} />}</Box>
        {over && (
          <ActionIcon variant="default" size="sm" aria-label="Close" onClick={close} data-testid="talk-close">
            <IconX size={14} />
          </ActionIcon>
        )}
      </Group>
      {talk.words.length > 0 && <Words words={talk.words} />}
      {talk.asked && <Question key={talk.asked.id} asked={talk.asked} say={say} />}
      {talk.say.length > 0 && (
        <Stack gap={6}>
          <Text size="xs" fw={650} c="dimmed">You can say</Text>
          <Group gap={6}>
            {talk.say.map((words) => (
              <Button
                key={words}
                variant="default"
                size="compact-sm"
                radius="xl"
                onClick={() => say(words)}
                styles={{ root: { height: "auto", paddingBlock: 4 }, label: { whiteSpace: "normal", textAlign: "left", lineHeight: 1.35 } }}
              >
                {words}
              </Button>
            ))}
          </Group>
        </Stack>
      )}
    </Stack>
  );
}
