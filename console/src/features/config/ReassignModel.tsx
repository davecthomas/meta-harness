import { useEffect, useRef, useState } from "react";
import { Alert, Button, Group, Modal, Select, Stack, Text } from "@mantine/core";
import { IconAlertTriangle } from "@tabler/icons-react";
import { useAction } from "../../action";
import { api, type ModelCatalog } from "../../api";
import { ActionButton } from "../../components/ActionButton";
import { Failed } from "../../components/Failed";
import { modelLabelWithPrice, providerName } from "./catalog";
import type { Staging } from "./ConfigViews";
import { CHAT_WARNING, ModelHelp } from "./ModelHelp";

export function ReassignModel({ model, staging, catalog, jobs, onClose }: {
  model: string; staging: Staging; catalog: ModelCatalog; jobs: string[]; onClose: () => void;
}) {
  const { document } = staging;
  const [choices, setChoices] = useState<string[]>();
  const [picked, setPicked] = useState<string | null>(null);
  const { act, failed } = useAction();
  const change = useAction();
  // If the draft changes under an open dialog, discard any late answer with it.
  const open = useRef(true);
  useEffect(() => {
    open.current = true;
    void act(async (run) => {
      const result = await run(api.previewModelChange(document, model));
      if ("choices" in result) setChoices(result.choices);
    });
    return () => { open.current = false; };
  }, [act, document, model]);
  const available = catalog.models.filter((m) => choices?.includes(m.name) && m.selectable && m.standing === "active");
  const next = available.find((m) => m.name === picked);
  const current = catalog.models.find((m) => m.name === model);
  return (
    <Modal opened centered size="lg" title="This model is in use" onClose={() => !change.busy && onClose()}>
      <Stack gap="md" style={{ overflowWrap: "anywhere" }}>
        <Alert color="yellow" icon={<IconAlertTriangle aria-hidden />}>
          <strong>{current ? modelLabelWithPrice(current) : model}</strong><br />Used by: {jobs.join(", ")}
        </Alert>
        {jobs.includes("Agent Chat") && <Alert color="yellow">{CHAT_WARNING}</Alert>}
        {failed ? <Failed failure={failed} /> : !choices ? <Text role="status">Checking replacements…</Text> :
          !available.length ? <Text role="alert">No active model fits every use. Allow another provider or change the assignments separately.</Text> :
          <>
            <Group gap={4} wrap="nowrap" align="end">
              <Select label="Replace with" placeholder="Pick a model" searchable flex={1} miw={0} comboboxProps={{ withinPortal: false }}
                value={next?.name ?? null} disabled={change.busy} onChange={(value) => { change.clear(); setPicked(value); }}
                data={available.map((choice) => ({ value: choice.name, label: `${providerName(choice.provider)} · ${choice.model}` }))}
                renderOption={({ option }) => {
                  const choice = available.find((item) => item.name === option.value);
                  return <span>{choice ? modelLabelWithPrice(choice) : option.label}
                    {!document.allowed.includes(option.value) && " · Adds to allowed models"}</span>;
                }}
                nothingFoundMessage="No matching models" />
              <ModelHelp about="Replace everywhere">
                Pick an active model that can do all the work listed here. Muxxy adds it to Allowed models if needed.
                If the same choice appears twice, Muxxy keeps the first one. Coding models keep their harness profiles.
              </ModelHelp>
            </Group>
            {next && <Text size="sm">{modelLabelWithPrice(next)}
              {!document.allowed.includes(next.name) && <strong> · Adds to allowed models</strong>}
            </Text>}
            <Text size="sm">Replace everywhere updates these assignments and removes the old model from Allowed models. Nothing changes until you review and save.</Text>
          </>}
        <Group justify="flex-end">
          <Button variant="default" disabled={change.busy} onClick={onClose}>Cancel</Button>
          {!!available.length && <ActionButton action={change} disabled={!next} doing="Checking…"
            run={async (run) => {
              if (!next) return;
              const result = await run(api.previewModelChange(document, model, next.name));
              if (open.current && "document" in result) {
                staging.stage([], result.document);
                onClose();
              }
            }}>Replace everywhere</ActionButton>}
        </Group>
      </Stack>
    </Modal>
  );
}
