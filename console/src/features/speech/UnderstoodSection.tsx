import { Group, Paper, Stack, Text, Title } from "@mantine/core";
import { IconExclamationCircle } from "@tabler/icons-react";
import { api } from "../../api";
import { ErrorAlert } from "../../components/ui";
import { useData } from "../../data";
import type { TalkLine } from "./api";
import { dateTimeWithZone } from "../../display";

// What Muxxy took each thing the person said to mean, on their Settings page: one line for each, by conversation,
// the newest conversation first. The planner writes each line's sentence and keeps none of the words
// (src/meta_harness/planner/talk_lines.py). Someone who has never talked with Muxxy has no section.
export function UnderstoodSection() {
  const { data: found, error } = useData(api.talkLog());
  const conversations = found?.conversations ?? [];
  if (!conversations.length && (found || !error)) return null;
  return (
    <Paper p="md" withBorder maw={720} mb="lg" id="understood" data-testid="understood">
      <Title order={2} size="h4" mb="sm">What Muxxy understood</Title>
      {/* A read that fails after the lines are shown keeps them, and the store reads them again. */}
      <ErrorAlert error={found ? null : error} />
      {/* The list scrolls in its own box, which the keyboard reaches. */}
      <Stack gap="md" mah={420} style={{ overflowY: "auto" }} tabIndex={0} role="region" aria-label="What Muxxy understood">
        {conversations.map(({ conversation, lines }) => (
          <Stack key={conversation} gap={4} data-testid="understood-conversation">
            <Text size="xs" fw={650} c="dimmed">{dateTimeWithZone(lines[0].at)}</Text>
            {lines.map((line, at) => <Said key={at} line={line} />)}
          </Stack>
        ))}
      </Stack>
    </Paper>
  );
}

// One line. A mark stands by what did not happen and by a question Muxxy found nothing for, so it is found at a glance.
function Said({ line }: { line: TalkLine }) {
  const not = line.ended === "refused" || line.ended === "failed" || line.ended === "missed";
  return (
    <Group gap={6} wrap="nowrap" align="flex-start" data-ended={line.ended}>
      {not && <IconExclamationCircle size={16} color="var(--mantine-color-red-7)" aria-hidden="true" style={{ flexShrink: 0, marginTop: 2 }} />}
      <Text size="sm" style={{ overflowWrap: "anywhere" }}>{line.says}</Text>
    </Group>
  );
}
