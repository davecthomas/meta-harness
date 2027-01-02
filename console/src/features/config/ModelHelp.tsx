import { useRef, useState, type ReactNode } from "react";
import { ActionIcon, Modal, Text } from "@mantine/core";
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
