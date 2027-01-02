import { useEffect, useSyncExternalStore, type ComponentType } from "react";
import { Link } from "react-router-dom";
import { Anchor, Box, Group, Paper, Stack, Text, ThemeIcon, Title } from "@mantine/core";
import { IconBolt, IconExternalLink, IconForms, IconMessageCircle, IconMicrophoneOff, IconQuestionMark } from "@tabler/icons-react";
import { api } from "../../api";
import { StateLabel, type State } from "../../components/StateLabel";
import { ErrorAlert } from "../../components/ui";
import { readNow, useData } from "../../data";
import type { TalkLine } from "./api";
import type { Conversation } from "./conversation";
import { counted, day, timeWithZone } from "../../display";
import { talk } from "./talk";
import { TalkPicture } from "./TalkPicture";

const TITLE = "Muxxy speech-to-speech history";

// What kind of thing the person said, as an icon in a color of its own. The icon's name says it in words.
const KINDS: Record<TalkLine["kind"], { icon: ComponentType<{ size?: number }>; color: string; name: string }> = {
  question: { icon: IconQuestionMark, color: "blue", name: "Question" },
  change: { icon: IconBolt, color: "violet", name: "Change" },
  page: { icon: IconExternalLink, color: "cyan", name: "Page" },
  form: { icon: IconForms, color: "pink", name: "Form" },
  stop: { icon: IconMicrophoneOff, color: "gray", name: "End" },
  reply: { icon: IconMessageCircle, color: "gray", name: "Reply" },
};

// How a request ended: green when it happened, gray when Muxxy asked something back, orange when it did not happen and
// red when something broke.
const ENDS: Record<TalkLine["ended"], { state: State; says: string }> = {
  answered: { state: "good", says: "Answered" },
  ran: { state: "good", says: "Done" },
  asked: { state: "info", says: "Asked you first" },
  unclear: { state: "info", says: "Asked you for more" },
  missed: { state: "warn", says: "Found nothing" },
  refused: { state: "warn", says: "Not done" },
  failed: { state: "attention", says: "Failed" },
};
// The same end in the words that fit what was asked for.
const FITS: Partial<Record<TalkLine["kind"], Partial<Record<TalkLine["ended"], string>>>> = {
  question: { refused: "Not answered" },
  page: { ran: "Opened", refused: "Not opened" },
  stop: { ran: "Stopped" },
};

// The ends a conversation's heading counts, since a person looks for them.
const COUNTED = ["refused", "failed"] as const;

// Lines one after another that say the same thing, as one line with how many times it was said.
function folded(lines: TalkLine[]): { line: TalkLine; times: number }[] {
  const same = (a: TalkLine, b: TalkLine) => a.says === b.says && a.about_id === b.about_id;
  const rows: { line: TalkLine; times: number }[] = [];
  for (const line of lines) {
    const last = rows.at(-1);
    if (last && same(last.line, line)) last.times += 1;
    else rows.push({ line, times: 1 });
  }
  return rows;
}

// The person's spoken conversations with Muxxy, on their Settings page, the newest first: each in a box of its own,
// with a row for each thing they said. A row says what Muxxy took it to mean and how it ended. The planner writes the
// rows and keeps none of the words (src/meta_harness/planner/talk_lines.py). Someone who has never talked with Muxxy
// has no section.
// conversation: a test gives its own.
export function UnderstoodSection({ conversation: held = talk }: { conversation?: Pick<Conversation, "watch" | "shown"> }) {
  const { data: found, error } = useData(api.talkLog());
  // The planner keeps each line before it says it in the conversation, so the log holds it by then.
  const understood = useSyncExternalStore(held.watch, held.shown).words.filter((line) => line.role === "understood").length;
  useEffect(() => {
    if (understood) void readNow(api.talkLog());
  }, [understood]);
  const conversations = found?.conversations ?? [];
  if (!conversations.length && (found || !error)) return null;
  return (
    <Paper p="md" withBorder maw={720} mb="lg" id="understood" data-testid="understood">
      <Group gap="sm" mb={4}>
        <TalkPicture faint={null} height={18} />
        <Title order={2} size="h4">{TITLE}</Title>
      </Group>
      <Text size="sm" c="dimmed" mb="sm">What Muxxy took each request to mean, and how it ended. Muxxy keeps none of your words.</Text>
      {/* A read that fails after the lines are shown keeps them, and the store reads them again. */}
      <ErrorAlert error={found ? null : error} />
      {/* The list scrolls in its own box, which the keyboard reaches. */}
      <Stack gap="sm" mah={480} style={{ overflowY: "auto" }} tabIndex={0} role="region" aria-label={TITLE}>
        {conversations.map(({ conversation, lines }) => <Talked key={conversation} lines={lines} />)}
      </Stack>
    </Paper>
  );
}

// One conversation: when it began, how many things the person said, and a row for each.
function Talked({ lines }: { lines: TalkLine[] }) {
  const { at } = lines[0];
  return (
    <Box data-testid="understood-conversation" style={{ flexShrink: 0, border: "1px solid var(--mantine-color-default-border)", borderRadius: "var(--mantine-radius-sm)", overflow: "hidden" }}>
      <Group justify="space-between" gap="xs" px="sm" py={6} bg="var(--mantine-color-default-hover)">
        <Title order={3} size="sm">{day(at)}, {timeWithZone(at)}</Title>
        <Group gap="sm">
          {COUNTED.map((ended) => {
            const count = lines.filter((line) => line.ended === ended).length;
            return count > 0 && <StateLabel key={ended} state={ENDS[ended].state}>{counted(count, ENDS[ended].says.toLowerCase(), ENDS[ended].says.toLowerCase())}</StateLabel>;
          })}
          <Text size="xs" c="dimmed">{counted(lines.length, "request")}</Text>
        </Group>
      </Group>
      {folded(lines).map(({ line, times }, at) => <Said key={at} line={line} times={times} />)}
    </Box>
  );
}

// One row: the kind of thing as an icon, what it was about with a link to the goal or the task, and how it ended.
function Said({ line, times }: { line: TalkLine; times: number }) {
  // A planner from before kinds answers without one, as during a deploy: the row then shows the line's sentence.
  const { kind = "question", subject = line.says, about_kind, about_id, about_title, ended, reason } = line;
  const { icon: Icon, color, name } = KINDS[kind];
  const page = about_kind === "goal" ? "goals" : "tasks";
  return (
    <Group gap="sm" wrap="nowrap" align="flex-start" px="sm" py={8} data-kind={kind} data-ended={ended} style={{ borderTop: "1px solid var(--mantine-color-default-border)" }}>
      <ThemeIcon variant="light" color={color} size={24} radius="xl" role="img" aria-label={name} title={name}>
        <Icon size={15} />
      </ThemeIcon>
      <Box pt={2} style={{ flex: 1, minWidth: 0, overflowWrap: "anywhere" }}>
        <Text size="sm">
          <Text span inherit fw={kind === "reply" ? undefined : 600} c={kind === "reply" ? "dimmed" : undefined}>{subject}</Text>
          {about_title && <>{" "}<Anchor component={Link} to={`/${page}/${about_id}`} inherit>{about_title}</Anchor></>}
          {times > 1 && <>{" "}<Text span size="xs" c="dimmed" style={{ whiteSpace: "nowrap" }}>{counted(times, "time")}</Text></>}
        </Text>
        {reason && <Text size="xs" c="dimmed" mt={2}>{reason}</Text>}
      </Box>
      <Box pt={2} style={{ flexShrink: 0 }}>
        <StateLabel state={ENDS[ended].state}>{FITS[kind]?.[ended] ?? ENDS[ended].says}</StateLabel>
      </Box>
    </Group>
  );
}
