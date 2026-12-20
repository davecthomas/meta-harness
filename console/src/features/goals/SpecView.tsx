import { useState } from "react";
import { Anchor, Code, Loader, Modal, ScrollArea, Text } from "@mantine/core";
import { api } from "../../api";
import { useData } from "../../data";
import { number } from "../../display";

// The document a goal reads, on the goal's page: its name, the one place Overview names its path, and its text when
// asked for. planned: the goal has a plan, so it says the plan came from the document.
export function SpecView({ goalId, spec, planned = false }: { goalId: string; spec: { name: string; chars: number }; planned?: boolean }) {
  const [opened, setOpened] = useState(false);
  const { data: read, error: unread } = useData(opened ? api.goalSpec(goalId) : null);
  const text = read?.text ?? null;
  const error = text === null && unread ? `The document could not be read: ${unread}. Close this and open it again.` : null;

  function open() {
    setOpened(true);
  }

  return (
    <>
      <Text size="sm" mb="sm" data-testid="goal-spec">
        {planned ? "Planned from the document" : "Reads the document"}{" "}
        <Anchor component="button" type="button" size="sm" onClick={open}>{spec.name}</Anchor>
        <Text span c="dimmed"> ({number(spec.chars)} characters)</Text>
      </Text>
      <Modal opened={opened} onClose={() => setOpened(false)} title={spec.name} size="xl">
        {error ? <Text size="sm" c="red" role="alert">{error}</Text> : text === null ? <Loader size="sm" /> : (
          <ScrollArea.Autosize mah="70vh">
            <Code block data-testid="goal-spec-text">{text}</Code>
          </ScrollArea.Autosize>
        )}
      </Modal>
    </>
  );
}
