import { useEffect, useRef, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { ActionIcon, Box, Button, Group, Loader, Stack, Text } from "@mantine/core";
import { IconMicrophone, IconVolume, IconX } from "@tabler/icons-react";
import { Failed } from "../../components/Failed";
import { money } from "../../display";
import { NO, YES, type Asked, type Line, type Shown } from "./conversation";
import { inputsOf } from "./spoken";

// What shows under the Talk button while a conversation is on and after it ends: whose turn it is, what both
// sides said, the question Muxxy waits on, what the person can say next, and at the end why it
// ended and what it cost.

// The heading of a question the planner asks.
const ASKS = "Muxxy asks";

const WHO: Record<Line["role"], string> = { user: "You", assistant: "Muxxy" };

// Whose turn it is, as an icon and plain words (components/StateLabel.tsx is the same shape, with its own icons).
function Turn({ state }: { state: Shown["state"] }) {
  const [icon, words] =
    state === "opening"
      ? [<Loader key="i" size={14} aria-hidden="true" />, "Connecting"]
      : state === "speaking"
        ? [<IconVolume key="i" size={16} color="var(--mantine-color-violet-6)" aria-hidden="true" />, "Muxxy is speaking"]
        : [
            <span key="i" className="mh-listen-throb" data-testid="talk-listening" style={{ display: "inline-flex", borderRadius: "50%" }}>
              <IconMicrophone size={16} color="var(--mantine-primary-color-filled)" aria-hidden="true" />
            </span>, "Listening",
          ];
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

// What both sides said, what Muxxy understood, oldest first, kept scrolled to the newest. It is in no live region:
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
        line.role === "understood" ? (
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

// Muxxy's question about a change: what will happen, what it is for, and the amount or the words it was given, with
// the words its button asks with. The two buttons answer as the person's own yes and no would. It is in no live
// region: Muxxy asks it aloud.
function Question({ asked, say }: { asked: Asked; say: (words: string) => void }) {
  const { given, about, says } = asked;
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
    <Stack gap={8} p="xs" role="group" aria-label={ASKS} style={{ border: "1px solid var(--mantine-primary-color-filled)", borderRadius: "var(--mantine-radius-sm)" }} data-testid="talk-question">
      <Text size="sm" fw={650}>{ASKS}</Text>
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
      <Text size="sm">{says}</Text>
      <Group gap="xs">
        <Button size="compact-sm" loading={pressed === YES} disabled={pressed === NO} onClick={() => press(YES)}>{YES}</Button>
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
