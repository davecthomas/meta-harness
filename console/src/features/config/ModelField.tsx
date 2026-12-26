import { Code, Stack, Text } from "@mantine/core";
import { InlineField } from "../../components/InlineField";
import { modelLabelWithPrice } from "./catalog";
import { hasDescription, ModelDescription } from "./ModelDescription";
import { ModelPicker } from "./ModelPicker";
import { useCatalogModels, useMissingProvider, useModelSelection } from "./ModelSelection";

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
  const display = current ? modelLabelWithPrice(current) : value ? <Code>{value}</Code> : undefined;
  const common = { ...field, value: value || null, display, empty: "pick a model" };
  if (models === null) return <InlineField {...common} kind="text" placeholder="engine:model" onCommit={onChange} />;
  // The current model is still valid, but it isn't an alternative to itself or to another fallback.
  const choices = models.filter((name) => !assigned?.includes(name)).map((name) => {
    const model = catalog.get(name);
    return { value: name, label: model ? modelLabelWithPrice(model) : name, model };
  });
  const readOnly = field.readOnly || (!!assigned && !choices.length);
  const commit = (name: string | null) => select([name ?? ""], () => onChange(name ?? ""));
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
