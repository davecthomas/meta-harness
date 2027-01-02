import { useState } from "react";
import { Button, Group, Paper, Stack, Text, UnstyledButton } from "@mantine/core";
import { IconChevronDown, IconChevronRight } from "@tabler/icons-react";
import type { Run } from "../../action";
import { api } from "../../api";
import { ActionButton } from "../../components/ActionButton";
import { Notice } from "../../components/Notice";
import { SectionTitle } from "../../components/ui";
import { useData } from "../../data";
import { modelName } from "../../display";
import type { ModelPlace } from "./api";
import { Reasons } from "./ConfigViews";
import { isTier, type ModelsDraft } from "./modelsDraft";
import { MoreSettings } from "./MoreSettings";
import { Offers } from "./Offers";
import { none, PlaceModels, PlaceNotes, type Listed } from "./PlaceModels";
import "./models.css";

// What the sysadmin should know about the version shown, each with the button that fixes it. The button stages the
// version the service made with the fix applied. When the service made none, it opens the menu of the place the
// warning is about. onPick: what the caller does first then, such as closing its dialog.
export function ModelWarnings({ draft, onPick }: { draft: ModelsDraft; onPick?: () => void }) {
  return draft.state.warnings.map((warning) => (
    <Notice key={`${warning.at}:${warning.says}`} tone="warning" mb="md" data-testid="model-warning">
      <Group justify="space-between" gap="sm">
        <Text size="sm" style={{ flex: "1 1 16rem" }}>{warning.says}</Text>
        {!draft.readOnly && (warning.fix.document ? (
          <ActionButton size="xs" variant="default" doing="Checking…" run={() => draft.change(warning.fix.document!)}>{warning.fix.label}</ActionButton>
        ) : (
          <Button size="xs" variant="default" onClick={() => {
            onPick?.();
            draft.pick(warning.at);
          }}>{warning.fix.label}</Button>
        ))}
      </Group>
    </Notice>
  ));
}

// One of Muxxy's own jobs: its name and the models it tries, the first in bold. Opened, it says what the job does
// and takes its models. The page opens it for the person when a warning's button points to it.
function Job({ place, draft, listed }: { place: ModelPlace; draft: ModelsDraft; listed: Listed }) {
  const [opened, setOpened] = useState(false);
  const open = opened || draft.picking === place.at;
  const [first, ...rest] = place.models.map(modelName);
  return (
    <div className="mh-job" data-testid={`place-${place.at}`}>
      <UnstyledButton className="mh-job-head" aria-expanded={open} onClick={() => setOpened(!open)}>
        <Text span fw={600} size="sm">{place.name}</Text>
        <Text span size="sm" className="mh-job-models">
          {first ? <><Text span fw={600} inherit>{first}</Text>{rest.length > 0 && `, then ${rest.join(", ")}`}</> : <Text span c="dimmed" inherit>{none(place)}</Text>}
        </Text>
        {open ? <IconChevronDown size={16} aria-hidden /> : <IconChevronRight size={16} aria-hidden />}
      </UnstyledButton>
      {open && (
        <Stack gap="xs" className="mh-job-body">
          <Text size="sm" c="dimmed">{place.does}</Text>
          <PlaceModels place={place} draft={draft} listed={listed} />
        </Stack>
      )}
      <PlaceNotes place={place} draft={draft} />
    </div>
  );
}

// Configuration, AI models, drawn from the one state the service gives for the version shown (config/ai_models.py
// `state`): what the sysadmin should know, what can be replaced, the models of each kind of coding task and of each
// of Muxxy's own jobs, then the settings few people change. Each model is picked from its place's own choices.
export function AiModelsView({ draft, profiles, replace }: {
  draft: ModelsDraft;
  // The harness profiles the service lists, for Tools and limits.
  profiles: string[];
  // Replaces the models of a swap everywhere, its send through `run`.
  replace: (run: Run, swap: Record<string, string>) => Promise<void>;
}) {
  // A catalog that cannot be read leaves the models without prices, and they still pick.
  const catalog = useData(api.configCatalog()).data;
  const prices = new Map((catalog?.models ?? []).map((model) => [model.name, model]));
  const listed: Listed = (name) => prices.get(name);
  const { places, problems } = draft.state;
  const tiers = places.filter(isTier);
  const jobs = places.filter((place) => place.at.startsWith("job:"));
  return (
    <div className="mh-models">
      {/* A problem about no place the page shows. */}
      <Reasons reasons={problems.filter((problem) => !places.some((place) => place.at === problem.at)).map((problem) => problem.says)} />
      <ModelWarnings draft={draft} />
      <Offers draft={draft} listed={listed} replace={replace} upToDate={!!catalog?.read_at} />
      <SectionTitle>Coding tasks</SectionTitle>
      <Paper withBorder className="mh-tiers">
        {tiers.map((place) => (
          <Stack key={place.at} gap="xs" p="md" className="mh-tier" data-testid={`place-${place.at}`}>
            <div>
              <Text fw={600}>{place.name}</Text>
              {place.does && <Text size="sm" c="dimmed">{place.does}</Text>}
            </div>
            <PlaceModels place={place} draft={draft} listed={listed} />
            <PlaceNotes place={place} draft={draft} />
          </Stack>
        ))}
        {!tiers.length && <Text size="sm" c="dimmed" p="md">No tiers yet, so no task can run. Add a tier under More settings.</Text>}
      </Paper>
      <SectionTitle>Muxxy's own work</SectionTitle>
      <Paper withBorder>
        {jobs.map((place) => <Job key={place.at} place={place} draft={draft} listed={listed} />)}
      </Paper>
      <MoreSettings draft={draft} profiles={profiles} listed={listed} />
    </div>
  );
}
