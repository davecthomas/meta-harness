import { useState } from "react";
import { Anchor, Text, UnstyledButton } from "@mantine/core";
import { IconExternalLink } from "@tabler/icons-react";
import type { CatalogModel } from "./api";

function providerPage(value?: string | null): string | undefined {
  if (!value || !/^https:\/\/[^/\\]/i.test(value) || !URL.canParse(value)) return;
  const url = new URL(value);
  if (url.protocol === "https:" && !url.username && !url.password) return url.href;
}

export function hasDescription(model?: CatalogModel): boolean {
  return !!(model?.description?.trim() || providerPage(model?.description_url));
}

// Keep the disclosure separate from the control that chooses the model.
export function ModelDescription({ model, compact }: { model?: CatalogModel; compact?: boolean }) {
  const [expanded, setExpanded] = useState("");
  if (!model) return null;
  const text = model.description?.trim();
  const url = providerPage(model.description_url);
  if (!text && !url) return null;
  if (!url && text && text.length <= 80) return <Text size="xs" c="dimmed">{text}</Text>;
  const open = expanded === model.name;
  const action = open ? "Less" : "More";
  return (
    <Text component="div" size="xs" c="dimmed" style={{ overflowWrap: "anywhere" }}>
      <div style={{ display: "flex", alignItems: "start", gap: 6 }}>
        {text && <Text component="span" size="xs" lineClamp={open ? undefined : compact ? 1 : 2} style={{ minWidth: 0, paddingTop: 3 }}>{text}</Text>}
        <UnstyledButton aria-expanded={open} aria-label={`${action} about ${model.name}`} style={{ flexShrink: 0 }}
          c="var(--mantine-color-anchor)" fz="xs" fw={600} mih={24} onClick={() => setExpanded(open ? "" : model.name)}>
          {action}
        </UnstyledButton>
      </div>
      {open && url && (
        <Anchor href={url} target="_blank" rel="noopener noreferrer" size="xs" display="inline-flex" mih={24}
          aria-label={`Provider page for ${model.name} (opens in a new tab)`}
          style={{ alignItems: "center", gap: 4 }}>
          Provider page <IconExternalLink size={13} aria-hidden />
        </Anchor>
      )}
    </Text>
  );
}
