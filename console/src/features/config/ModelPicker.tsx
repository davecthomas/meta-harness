import { useState, type KeyboardEvent } from "react";
import { ActionIcon, Group, Input, Paper, Text, TextInput, UnstyledButton } from "@mantine/core";
import { useClickOutside } from "@mantine/hooks";
import { IconCheck, IconChevronDown, IconSearch, IconX } from "@tabler/icons-react";
import type { CatalogModel } from "./api";
import { modelLabelWithPrice } from "./catalog";
import { ModelDescription } from "./ModelDescription";

export interface ModelChoice {
  value: string;
  label: string;
  model?: CatalogModel;
}

export function ReplacementPicker({ label, choices, value, disabled, onChange }: {
  label: string; choices: ModelChoice[]; value: string; disabled: boolean; onChange: (value: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [trigger, setTrigger] = useState<HTMLButtonElement | null>(null);
  const current = choices.find((item) => item.value === value);
  return (
    <div style={{ flex: 1, minWidth: 0 }}>
      <Input component="button" type="button" ref={setTrigger} aria-label={label} aria-expanded={open}
        disabled={disabled} onClick={() => setOpen(!open)} rightSection={<IconChevronDown size={14} />}
        styles={{ input: { textAlign: "left", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" } }}>
        {current?.model ? modelLabelWithPrice(current.model) : current?.label ?? "Pick a model"}
      </Input>
      {open && !disabled && <ModelPicker label={label} choices={choices} value={value}
        cancel={() => setOpen(false)} trigger={trigger} pick={(name) => { setOpen(false); trigger?.focus(); onChange(name); }} />}
    </div>
  );
}

// A listbox option cannot contain a link or button. Put the choice and its
// disclosure side by side in the tab order, with arrow keys between choices.
export function ModelPicker({ label, choices, value, pick, cancel, trigger }: {
  label: string; choices: ModelChoice[]; value: string; pick: (value: string) => void; cancel: () => void;
  trigger?: HTMLButtonElement | null;
}) {
  const [query, setQuery] = useState("");
  const box = useClickOutside<HTMLDivElement>((event) => { if (!trigger?.contains(event.target as Node)) cancel(); });
  const close = () => { cancel(); trigger?.focus(); };
  const search = query.trim().toLowerCase();
  const matches = choices.filter((c) => [c.value, c.label, c.model?.description].join(" ").toLowerCase().includes(search));
  const keys = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      close();
    } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      const items = [...event.currentTarget.querySelectorAll<HTMLElement>("input, [data-choice]")];
      const index = items.indexOf(event.target as HTMLElement);
      if (index < 0) return;
      event.preventDefault();
      items[index + (event.key === "ArrowDown" ? 1 : -1)]?.focus();
    }
  };
  return (
    <Paper ref={box} withBorder p={6} className="model-picker" role="group" aria-label={`${label} choices`}>
      <div role="presentation" onKeyDown={keys}
        onBlur={(e) => { if (e.relatedTarget && e.relatedTarget !== trigger && !e.currentTarget.contains(e.relatedTarget)) cancel(); }}>
        <Group gap={4} wrap="nowrap">
          <TextInput autoFocus size="xs" flex={1} miw={0} aria-label={label} placeholder="Search models"
            leftSection={<IconSearch size={14} />} value={query} onChange={(e) => setQuery(e.currentTarget.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && matches.length === 1 && !e.nativeEvent.isComposing) {
                e.preventDefault();
                pick(matches[0].value);
              }
            }} />
          <ActionIcon variant="subtle" color="gray" aria-label={`Close ${label} choices`} onClick={close}><IconX size={16} /></ActionIcon>
        </Group>
        <div style={{ marginTop: 6, borderTop: "1px solid var(--mantine-color-default-border)",
          maxHeight: "min(20rem, 45vh)", overflowY: "auto", overflowWrap: "anywhere" }}>
          {matches.map((item) => (
            <div key={item.value} style={{ padding: 6, borderBottom: "1px solid var(--mantine-color-default-border)" }}>
              <UnstyledButton data-choice w="100%" mih={24} fz="sm" fw={500} aria-pressed={item.value === value}
                onClick={() => pick(item.value)} style={{ textAlign: "left" }}>
                {item.label} {item.value === value && <IconCheck size={14} aria-hidden />}
              </UnstyledButton>
              <ModelDescription model={item.model} compact />
            </div>
          ))}
          {!matches.length && <Text p="xs" size="sm">No matching models</Text>}
        </div>
      </div>
    </Paper>
  );
}
