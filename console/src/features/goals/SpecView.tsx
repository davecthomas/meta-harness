import { useState } from "react";
import { Anchor, Code, Loader, Modal, ScrollArea, Text } from "@mantine/core";
import { api } from "../../api";
import { useData } from "../../data";
import { number } from "../../display";

// A goal's document by its name, which opens its text. The page's heading and Overview both name it with this.
export function SpecLink({ goalId, spec, size = "sm" }: { goalId: string; spec: { name: string }; size?: "xs" | "sm" }) {
  const [opened, setOpened] = useState(false);
  const { data: read, error: unread } = useData(opened ? api.goalSpec(goalId) : null);
  const text = read?.text ?? null;
  const error = text === null && unread ? `The document could not be read: ${unread}. Close this and open it again.` : null;

  return (
    <>
      <Anchor component="button" type="button" size={size} ta="left" style={{ overflowWrap: "anywhere" }} onClick={() => setOpened(true)}>{spec.name}</Anchor>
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

// The document a goal reads, on Overview: its name, its length, and its text when asked for. planned: the goal has a
// plan, so it says the plan came from the document.
export function SpecView({ goalId, spec, planned = false }: { goalId: string; spec: { name: string; chars: number }; planned?: boolean }) {
  return (
    <Text size="sm" mb="sm" data-testid="goal-spec">
      {planned ? "Planned from the document" : "Reads the document"}{" "}
      <SpecLink goalId={goalId} spec={spec} />
      <Text span c="dimmed"> ({number(spec.chars)} characters)</Text>
    </Text>
  );
}
