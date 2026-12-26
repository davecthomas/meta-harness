import { useState } from "react";
import { Anchor, Text, UnstyledButton } from "@mantine/core";
import { IconExternalLink } from "@tabler/icons-react";
import type { CatalogModel } from "./api";

function providerPage(value?: string | null): URL | undefined {
  if (!value || !/^https:\/\/[^/\\]/i.test(value) || !URL.canParse(value)) return;
  const url = new URL(value);
  if (url.protocol === "https:" && !url.username && !url.password) return url;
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
  if (!url && text && text.length <= 80) return <Text className="model-description" size="xs" c="dimmed">{text}</Text>;
  const open = expanded === model.name;
  const action = open ? "Less" : "More";
  return (
    <Text component="div" className="model-description" size="xs" c="dimmed" style={{ overflowWrap: "anywhere" }}>
      <div style={{ display: "flex", alignItems: "start", gap: 6 }}>
        {text && <Text component="span" inherit lineClamp={open ? undefined : compact ? 1 : 2} style={{ minWidth: 0, paddingTop: 3 }}>{text}</Text>}
        <UnstyledButton aria-expanded={open} aria-label={`${action} about ${model.name}`} style={{ flexShrink: 0 }}
          c="var(--mantine-color-anchor)" fz="inherit" fw={600} onClick={() => setExpanded(open ? "" : model.name)}>
          {action}
        </UnstyledButton>
      </div>
      {open && url && (
        <Anchor href={url.href} target="_blank" rel="noopener noreferrer" fz="inherit" display="inline-flex"
          aria-label={`Provider page for ${model.name} at ${url.hostname} (opens in a new tab)`}
          style={{ alignItems: "center", flexWrap: "wrap", columnGap: 4 }}>
          <span style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
            Provider page <IconExternalLink size={13} aria-hidden />
          </span>
          <span>{url.hostname}</span>
        </Anchor>
      )}
    </Text>
  );
}
