import { useState } from "react";
import { Anchor, Code, Loader, Modal, ScrollArea, Text } from "@mantine/core";
import { api } from "../../api";
import { useData } from "../../data";

// The specification a goal was planned from, on the goal's page: its name, and its text when asked for. beforePlan:
// the goal has not reached its plan, so it only reads the document.
export function SpecView({ goalId, spec, beforePlan = false }: { goalId: string; spec: { name: string; chars: number }; beforePlan?: boolean }) {
  const [opened, setOpened] = useState(false);
  const { data: read, error: unread } = useData(opened ? api.goalSpec(goalId) : null);
  const text = read?.text ?? null;
  const error = text === null && unread ? `The specification could not be read: ${unread}. Close this and open it again.` : null;

  function open() {
    setOpened(true);
  }

  return (
    <>
      <Text size="sm" mb="sm" data-testid="goal-spec">
        {beforePlan ? "Reads the document" : "Planned from the specification"}{" "}
        <Anchor component="button" type="button" size="sm" onClick={open}>{spec.name}</Anchor>
        <Text span c="dimmed"> ({spec.chars.toLocaleString()} characters)</Text>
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
