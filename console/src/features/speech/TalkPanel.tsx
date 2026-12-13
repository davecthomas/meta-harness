import { useEffect, useRef } from "react";
import { Link } from "react-router-dom";
import { ActionIcon, Box, Button, Group, Loader, Stack, Text } from "@mantine/core";
import { IconMicrophone, IconVolume, IconX } from "@tabler/icons-react";
import { Failed } from "../../components/Failed";
import { usd } from "../../money";
import type { Line, Shown } from "./conversation";

// What shows under the Talk button while a conversation is on and after it ends: whose turn it is, what both
// sides said, what the person can say next, and at the end why it ended and what it cost.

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

// What both sides said, oldest first, kept scrolled to the newest. It is in no live region: Muxxy says its words
// aloud, and a screen reader reading them too would talk over it.
function Words({ words }: { words: readonly Line[] }) {
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [words]);
  return (
    <Stack ref={box} gap={6} mah={230} p="xs" style={{ overflowY: "auto", border: "1px solid var(--mantine-color-default-border)", borderRadius: "var(--mantine-radius-sm)" }} data-testid="talk-words">
      {words.map((line, at) => (
        <Group key={at} gap={8} wrap="nowrap" align="flex-start" data-role={line.role}>
          <Text size="xs" fw={650} c="dimmed" w={42} pt={2} style={{ flexShrink: 0 }}>{WHO[line.role]}</Text>
          <Text size="sm" c={line.final ? undefined : "dimmed"}>{line.text}</Text>
        </Group>
      ))}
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
    const cost = Number(talk.ended.usd) > 0 ? ` It cost ${usd(talk.ended.usd)}.` : "";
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
                styles={{ root: { height: "auto", paddingBlock: 4 }, label: { whiteSpace: "normal", textAlign: "left" } }}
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
