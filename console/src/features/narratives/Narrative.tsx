import { AiTyping } from "../../components/AiWriting";
import { useState } from "react";
import { Button, Group, Loader, Paper, SegmentedControl, Stack, Text, Title, UnstyledButton } from "@mantine/core";
import { IconCheck, IconChevronDown, IconChevronRight, IconCopy } from "@tabler/icons-react";
import { api } from "../../api";
import { useData } from "../../data";
import { beingWritten } from "./api";
import { ErrorAlert, when } from "../../components/ui";
import { openText } from "../../components/ReadFailed";
import { Said } from "../../components/Said";
import { copyText } from "../../components/copyText";

const CHOSEN = "mh:narrative-persona";
function remembered(): string {
  try {
    return localStorage.getItem(CHOSEN) ?? "";
  } catch {
    return "";
  }
}

// A narrative summary for one kind of reader, for passing on: of a goal, or across goals on the Overview. It
// is folded until asked for, so opening a page writes nothing. The reader is picked from the ones the planning
// configuration lists, and the text is copied with one button. The store reads an open one again when what it is
// about changes, and on a pace while the planner writes it (narratives/api.ts).
export function Narrative({ title, goalId = null }: {
  title: string;
  // The goal the narrative is about; none for the one across the running goals.
  goalId?: string | null;
}) {
  const [opened, setOpened] = useState(false);
  const [chosen, setChosen] = useState(remembered);
  // The text last copied, and whether the browser took it: a new text shows Copy again.
  const [copied, setCopied] = useState<{ text: string; ok: boolean } | null>(null);

  const readers = useData(opened ? api.narrativePersonas() : null);
  const personas = readers.data?.personas ?? null;
  // The reader picked, while the configuration still lists it; else the first one listed.
  const persona = personas ? (personas.some((p) => p.id === chosen) ? chosen : personas[0]?.id ?? "") : "";
  const shown = opened && persona ? api.narrative(goalId, persona) : null;
  const held = useData(shown);
  const { data: read, error, loading } = held;
  // A narrative being written is read on a pace until it is there.
  const writing = beingWritten(held);
  useData(shown && writing ? api.narrative(goalId, persona, true) : null);

  function choose(next: string) {
    setChosen(next);
    try {
      localStorage.setItem(CHOSEN, next);
    } catch {
      // The choice is a convenience: without storage it lasts for this page.
    }
  }

  async function copy() {
    if (!read?.text) return;
    // A browser may refuse the clipboard: the text is on the page to select by hand.
    setCopied({ text: read.text, ok: await copyText(read.text) });
  }
  const copiedNow = copied && read && copied.text === read.text ? (copied.ok ? "yes" : "no") : null;

  return (
    <Paper withBorder p="sm" mb="md" data-testid="narrative">
      <Group justify="space-between" wrap="nowrap">
        <UnstyledButton onClick={() => setOpened((now) => !now)} aria-expanded={opened} aria-label={title}>
          <Group gap={6} wrap="nowrap">
            {opened ? <IconChevronDown size={16} /> : <IconChevronRight size={16} />}
            <Title order={2} size="h5">{title}</Title>
          </Group>
        </UnstyledButton>
        {opened && personas && personas.length > 1 && (
          <SegmentedControl
            size="xs"
            aria-label="Written for"
            value={persona}
            onChange={choose}
            data={personas.map((p) => ({ value: p.id, label: p.label }))}
          />
        )}
      </Group>
      {opened && (
        <Stack gap="xs" mt="sm">
          {personas && personas.length === 0 && (
            <Text size="sm">No readers yet. An admin adds them under Configuration, Planning (narratives.personas).</Text>
          )}
          {/* Closing the section and opening it again lists them again. */}
          {!personas && readers.error && <ErrorAlert error={`The readers could not be listed: ${openText(readers.error)}.`} next="Close this and open it again." />}
          {shown && loading && <Group gap="xs"><Loader size="xs" /><Text size="sm" c="dimmed">Reading the narrative.</Text></Group>}
          {writing && read && (
            <Group gap="xs" data-testid="narrative-writing" role="status">
              <Loader size="xs" />
              <Text size="sm" c="dimmed">
                {read.text ? "Something changed, so AI is writing a new one. This is the previous one." : <AiTyping>AI is writing it</AiTyping>}
              </Text>
            </Group>
          )}
          {/* Why there is no narrative to show: none was read, or the read after one being written failed. */}
          {error && (!read || read.writing) && <ErrorAlert error={error} />}
          {read && read.text && (
            <>
              <Text size="sm" style={{ whiteSpace: "pre-wrap" }} data-testid="narrative-text">{read.text}</Text>
              <Group gap="sm">
                <Button size="compact-sm" variant="default" leftSection={copiedNow === "yes" ? <IconCheck size={14} /> : <IconCopy size={14} />} onClick={() => void copy()}>
                  {copiedNow === "yes" ? "Copied" : "Copy"}
                </Button>
                <Text size="xs" c="dimmed">
                  {read.written_at ? `Written ${when(read.written_at)}.` : ""}
                  {read.writing ? "" : read.stale ? <> It is out of date. <Said raw={read.why} inline /></> : " AI writes it again only when something changes."}
                </Text>
              </Group>
              {copiedNow === "no" && <Text size="xs" c="orange">This browser would not copy it. Select the text above and copy it by hand.</Text>}
            </>
          )}
          {read && !read.text && !read.writing && <Text size="sm" c="dimmed">No goal is running, so there is nothing to summarize.</Text>}
        </Stack>
      )}
    </Paper>
  );
}
