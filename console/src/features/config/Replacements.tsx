import { useEffect, useRef, useState } from "react";
import { Alert, Group, NativeSelect, Paper, Stack, Text } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { IconSwitchHorizontal } from "@tabler/icons-react";
import { api, ApiError, type ModelReplacement } from "../../api";
import { useAction, type Run } from "../../action";
import { ActionButton } from "../../components/ActionButton";
import { SectionTitle } from "../../components/ui";
import { number } from "../../display";
import { modelLabelWithPrice, price, stops } from "./catalog";
import { Reasons } from "./ConfigViews";
import { hasDescription, ModelDescription } from "./ModelDescription";
import { CHAT_WARNING, ModelHelp, modelLabel, PRICE_HELP } from "./ModelHelp";
import { ReplacementPicker, type ModelChoice } from "./ModelPicker";

const REMOVE = "remove-from-allowed";
const TIER_REPLACEMENT = "If a coding tier uses the model, its replacement needs a verified output limit.";
const EMBEDDING_WARNING = "The next search rebuilds embeddings for the open goals it checks. This can take longer and cost more. Check the similarity cut-off under Planning after the switch.";

function ReplacementRow({ row, allowed, value, onChange, readOnly, busy, reasons }: {
  row: ModelReplacement; allowed: string[]; value: string; onChange: (value: string) => void;
  readOnly?: boolean; busy: boolean; reasons: string[];
}) {
  const { model, choices, used_by: jobs } = row;
  const next = choices.find((choice) => choice.name === value);
  const label = `Replace ${model.name}`;
  const options: ModelChoice[] = [
    { value: "", label: "Pick a model" },
    ...choices.map((choice) => ({
      value: choice.name, model: choice,
      label: modelLabelWithPrice(choice) + (model.replacement === choice.name ? " · Suggested" : "")
        + (allowed.includes(choice.name) ? "" : " · Adds to allowed models"),
    })),
  ];
  if (!jobs.length) options.push({ value: REMOVE, label: "Remove from allowed" });
  return (
    <div className="model-block" role="group" aria-label={model.name}>
      <div className="replacement-row">
        <div>
          <Text size="sm" fw={600}>{model.name}</Text>
          <Text size="sm" c="dimmed">{model.standing === "retired" ? "Retired" : "Deprecated"}</Text>
          <ModelDescription model={model} compact />
        </div>
        <div><span className="model-column">Stops working</span>{stops(model)}</div>
        <div><span className="model-column">Used by</span>{jobs.join(", ") || "Nothing"}</div>
        <div className="replacement-pick">
          <span className="model-column">Replace with</span>
          <Group wrap="nowrap" gap={4} align="start">
            {readOnly ? <Text size="sm" c="dimmed">A sysadmin chooses</Text> : choices.some(hasDescription) ? (
              <ReplacementPicker label={label} choices={options} value={value} disabled={busy} onChange={onChange} />
            ) : (
              <NativeSelect aria-label={label} value={value} disabled={busy} flex={1} onChange={(e) => onChange(e.currentTarget.value)}>
                {options.map((choice) => <option key={choice.value} value={choice.value}>{choice.label}</option>)}
              </NativeSelect>
            )}
            <ModelHelp about={label}>
              Pick an active model that can do the same work from a provider you already allow.
              {jobs.length > 0 && model.kinds.includes("completions") && ` ${TIER_REPLACEMENT}`}
              {" "}The gateway may suggest one. A model you choose joins Allowed models if needed.
              {" "}{jobs.length ? `Saving changes these assignments: ${jobs.join(", ")}.` : "Nothing uses this model. You can remove it without a replacement."}
            </ModelHelp>
          </Group>
          {!choices.length && <Text size="sm">No active model fits from your providers. Turn on another provider in Allowed models and save.</Text>}
          {next && <Text size="sm">{next.name}{!allowed.includes(next.name) && " · Adds to allowed models"}</Text>}
          <ModelDescription model={next} compact />
        </div>
        <div className="replacement-price">
          <span className="model-column">Price per 1M tokens</span>
          <Text size="sm" c="dimmed">{price(model)}</Text>
          {next && <Text size="sm" fw={600}>→ {price(next)}</Text>}
        </div>
      </div>
      {jobs.includes("Agent Chat") && <Alert color="yellow" mx="sm" mb="sm">{CHAT_WARNING}</Alert>}
      {jobs.includes("Find similar goals") && <Alert color="yellow" mx="sm" mb="sm">{EMBEDDING_WARNING}</Alert>}
      <Reasons reasons={reasons} />
    </div>
  );
}

// The service owns the row and choice order. Only send choices that are still on
// screen after a refresh. A different saved version starts a new set of choices.
export function Replacements({ rows: offered, allowed, readOnly, resolveEdits }: {
  rows: ModelReplacement[]; allowed: string[]; readOnly?: boolean; resolveEdits?: () => void;
}) {
  const [picks, setPicks] = useState<Record<string, string>>({});
  const [reasons, setReasons] = useState<string[]>([]);
  const rows = offered.map((row) => ({ ...row, choices: row.choices.filter((choice) => choice.selectable && choice.standing === "active") }));
  const action = useAction();
  const panel = useRef<HTMLElement>(null);
  useEffect(() => {
    if (window.location.hash === "#models-to-replace") panel.current?.scrollIntoView({ block: "start" });
  }, []);
  const replacements: Record<string, string | null> = {};
  for (const row of rows) {
    const name = row.model.name;
    const picked = picks[name];
    if (picked === REMOVE && !row.used_by.length) replacements[name] = null;
    else if (row.choices.some((choice) => choice.name === picked)) replacements[name] = picked;
  }
  const count = Object.keys(replacements).length;
  const target = (reason: string) => rows.find(({ model }) => reason.startsWith(`${model.name}:`) || reason.startsWith(`${model.name} `));

  async function save(run: Run) {
    if (resolveEdits) return resolveEdits();
    setReasons([]);
    try {
      const saved = await run(api.replaceModels(replacements));
      setPicks({});
      notifications.show({ color: "teal", title: "AI models saved", message: `Version ${number(saved.version)} is active.` });
    } catch (error) {
      if (error instanceof ApiError && error.reasons.length) return setReasons(error.reasons);
      throw error;
    }
  }

  return (
    <section ref={panel} className="model-section" id="models-to-replace" aria-label="Models to replace">
      <SectionTitle right={modelLabel("Price per 1M tokens", `${PRICE_HELP} Pick a model to compare its price with the current one.`)}>
        {modelLabel("Models to replace", `These allowed models are going away. A past date doesn't mean the model has stopped working. A retired model no longer works. Used by shows which assignments will change. ${TIER_REPLACEMENT}`)}
      </SectionTitle>
      <Paper withBorder>
        <div className="replacement-row replacement-head" aria-hidden="true">
          <span>Model</span><span>Stops working</span><span>Used by</span><span>Replace with</span><span>Price per 1M tokens</span>
        </div>
        {rows.map((row) => (
          <ReplacementRow key={row.model.name} row={row} allowed={allowed} readOnly={readOnly} busy={action.busy}
            reasons={reasons.filter((reason) => target(reason) === row)}
            value={readOnly ? "" : replacements[row.model.name] === null ? REMOVE : replacements[row.model.name] ?? ""}
            onChange={(value) => {
              action.clear();
              setReasons([]);
              setPicks({ ...picks, [row.model.name]: value });
            }} />
        ))}
        <Stack className="model-block" p="sm" gap="xs">
          <Reasons reasons={reasons.filter((reason) => !target(reason))} />
          {reasons.length > 0 && <Text size="sm" role="alert">Nothing changed. Check the rows above and try again.</Text>}
          {resolveEdits && <Text size="sm">Save or discard your edits first. After saving, choose replacements again from the updated list.</Text>}
          <Group justify="space-between">
            <Text size="sm" c="dimmed">{count > 0 && `${number(count)} selected. `}Only the rows you choose will change.</Text>
            <Group gap={4}>
              {!readOnly && <ActionButton run={save} action={action} doing="Replacing…" leftSection={<IconSwitchHorizontal size={16} />} disabled={!count}>Replace models</ActionButton>}
              <ModelHelp about="Replace models">
                Choose at least one replacement or removal. Return a row to Pick a model to leave it alone.
                Replace models updates all affected jobs and removes the old models in one version. Work already running keeps its model.
              </ModelHelp>
            </Group>
          </Group>
        </Stack>
      </Paper>
    </section>
  );
}
