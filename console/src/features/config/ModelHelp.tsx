import { useRef, useState, type ReactNode } from "react";
import { ActionIcon, Group, Modal, Text } from "@mantine/core";
import { IconInfoCircle } from "@tabler/icons-react";

// The backdrop takes the dismissing click, even over a checkbox. Mount only the open
// dialog: an expanded catalog can have hundreds of help buttons.
export function ModelHelp({ about, children }: { about: string; children: ReactNode }) {
  const [opened, setOpened] = useState(false);
  const button = useRef<HTMLButtonElement>(null);
  const label = `What's this for? ${about}`;
  return (
    <>
      <ActionIcon ref={button} className="model-help" variant="subtle" color="gray" aria-haspopup="dialog" aria-label={label} title={label} onClick={() => setOpened(true)}>
        <IconInfoCircle size={17} />
      </ActionIcon>
      {opened && (
        <Modal opened centered size="sm" title={about} closeButtonProps={{ "aria-label": "Close help" }}
          onClose={() => { setOpened(false); button.current?.focus(); }}>
          <Text size="sm" component="div" style={{ overflowWrap: "anywhere" }}>{children}</Text>
        </Modal>
      )}
    </>
  );
}

export function modelLabel(label: string, info: string) {
  return <Group component="span" gap={4} wrap="nowrap">{label}<ModelHelp about={label}>{info}</ModelHelp></Group>;
}

export const PRICE_HELP = "In is the cost of what you send. Out is the cost of the reply. Both prices are per million tokens. Voice prices cover audio tokens. Embeddings have only an input price.";
export const CODING_HELP = "Coding tiers need a verified output limit so Muxxy knows how long each reply can be. Other jobs and classifiers don't need this limit.";
export const CHAT_WARNING = "Everyone who uses Agent Chat has to turn their agents on again.";
export const SAVE_HELP = "Edit draft JSON opens all your unsaved changes. Review and save lists your edits. Save them together as one version, or go back to keep editing. Discard drops your edits. Choose replacements separately under Models to replace.";
