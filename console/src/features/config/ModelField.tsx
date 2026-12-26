import { useState } from "react";
import { Button, Code, Group, Stack, Text, TextInput } from "@mantine/core";
import { IconPlus } from "@tabler/icons-react";
import { InlineField } from "../../components/InlineField";
import { modelLabelWithPrice } from "./catalog";
import { hasDescription, ModelDescription } from "./ModelDescription";
import { ModelPicker } from "./ModelPicker";
import { useCatalogModels, useMissingProvider, useModelSelection } from "./ModelSelection";

function useChoices(models: string[] | null, assigned: string[] = []) {
  const catalog = useCatalogModels();
  return (models ?? []).filter((name) => name.trim() && !assigned.includes(name)).map((name) => {
    const model = catalog.get(name);
    return { value: name, label: model ? modelLabelWithPrice(model) : name, model };
  });
}

// Opening a picker is not a draft edit. Only a confirmed choice appends a row.
export function AddModel({ label, text, models, assigned, onAdd }: {
  label: string; text?: string; models: string[] | null; assigned?: string[]; onAdd: (name: string) => void;
}) {
  const [trigger, setTrigger] = useState<HTMLButtonElement | null>(null);
  const [typed, setTyped] = useState("");
  const choices = useChoices(models, assigned);
  const select = useModelSelection();
  const close = () => { setTrigger(null); setTyped(""); };
  const pick = (name: string) => {
    if (!name || assigned?.includes(name)) return;
    close();
    trigger?.focus();
    select([name], () => onAdd(name));
  };
  return (
    <Stack gap={6} w={trigger ? "100%" : undefined}>
      <Button variant="default" size="xs" leftSection={<IconPlus size={14} />} aria-label={label}
        aria-expanded={!!trigger} disabled={!!models && !choices.length} style={{ alignSelf: "start" }}
        onClick={(event) => trigger ? close() : setTrigger(event.currentTarget)}>
        {text ?? label}
      </Button>
      {trigger && (models ? (
        <ModelPicker label={label} choices={choices} value="" pick={pick} cancel={close} trigger={trigger} />
      ) : (
        <Group component="form" onSubmit={(event) => { event.preventDefault(); pick(typed.trim()); }}>
          <TextInput autoFocus label="Model name" placeholder="engine:model" value={typed}
            onChange={(e) => setTyped(e.currentTarget.value)} />
          <Button type="submit" disabled={!typed.trim() || assigned?.includes(typed.trim())}>Add</Button>
          <Button variant="default" onClick={close}>Cancel</Button>
        </Group>
      ))}
    </Stack>
  );
}

// Show the saved name even when it is no longer a choice. Never add it back
// to the picker: a retired model can keep its place but cannot gain a new one.
export function ModelField({ models, assigned, value, coding, onChange, ...field }: {
  models: string[] | null; value: string; label: string; changed: boolean;
  assigned?: string[]; coding?: boolean; readOnly?: boolean; reasons?: string[]; onChange: (value: string) => void;
}) {
  const select = useModelSelection();
  const catalog = useCatalogModels();
  const current = catalog.get(value);
  const missing = useMissingProvider(value);
  const choices = useChoices(models, assigned);
  const display = current ? modelLabelWithPrice(current) : value ? <Code>{value}</Code> : undefined;
  const common = { ...field, value: value || null, display, empty: "pick a model" };
  const commit = (name: string | null) => {
    if (!name?.trim()) return "Pick a model or cancel this edit.";
    if (assigned?.includes(name.trim()) && name.trim() !== value) return "This job already uses that model.";
    select([name.trim()], () => onChange(name.trim()));
  };
  if (models === null) return <InlineField {...common} kind="text" placeholder="engine:model" onCommit={commit} />;
  const readOnly = field.readOnly || !choices.length;
  return (
    <Stack gap={2}>
      {hasDescription(current) || choices.some((c) => hasDescription(c.model)) ? (
        <InlineField {...common} readOnly={readOnly} kind="picker" value={value} onCommit={commit} details={<ModelDescription key={value} model={current} compact />}
          input={(pick, cancel) => <ModelPicker label={field.label} choices={choices} value={value} pick={pick} cancel={cancel} />} />
      ) : <InlineField {...common} readOnly={readOnly} kind="select" searchable data={choices} onCommit={commit} />}
      {value && !models.includes(value) && <Text size="sm">No longer a choice. {missing ? `Check ${missing} under Allowed models.` :
        coding && models.length ? "Pick a text model with a verified output limit." : "Check Allowed models."}</Text>}
      {!models.length && <Text size="sm">{coding ? "Allow a text model with a verified output limit first." : "Allow a model for this job first."}</Text>}
    </Stack>
  );
}
