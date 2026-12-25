import { Code, Stack, Text } from "@mantine/core";
import { InlineField } from "../../components/InlineField";
import { useModelLabels, useModelSelection } from "./ModelSelection";

// Show the saved name even when it is no longer a choice. Never add it back
// to the picker: a retired model can keep its place but cannot gain a new one.
export function ModelField({ models, value, coding, onChange, ...field }: {
  models: string[] | null; value: string; label: string; changed: boolean;
  coding?: boolean; readOnly?: boolean; reasons?: string[]; onChange: (value: string) => void;
}) {
  const select = useModelSelection();
  const labels = useModelLabels();
  const display = labels.get(value) ?? (value ? <Code>{value}</Code> : undefined);
  const common = { ...field, value: value || null, display, empty: "pick a model" };
  if (models === null) return <InlineField {...common} kind="text" placeholder="engine:model" onCommit={onChange} />;
  return (
    <Stack gap={2}>
      <InlineField {...common} kind="select" searchable
        data={models.map((name) => ({ value: name, label: labels.get(name) ?? name }))}
        onCommit={(name) => select([name ?? ""], () => onChange(name ?? ""))} />
      {value && !models.includes(value) && <Text size="sm">No longer a choice. {coding && models.length ? "Pick a text model with a verified output limit." : "Check Allowed models."}</Text>}
      {!models.length && <Text size="sm">{coding ? "Allow a text model with a verified output limit first." : "Allow a model for this job first."}</Text>}
    </Stack>
  );
}
