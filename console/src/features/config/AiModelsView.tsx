import { useState } from "react";
import { ActionIcon, Alert, Badge, Group, Paper, Stack, Text, Tooltip, UnstyledButton } from "@mantine/core";
import { IconArrowDown, IconArrowUp, IconChevronDown, IconChevronRight, IconTrash } from "@tabler/icons-react";
import { api } from "../../api";
import { InlineField } from "../../components/InlineField";
import { ErrorAlert, SectionTitle } from "../../components/ui";
import { number } from "../../display";
import type { AiModelJob } from "./api";
import { AllowedModels } from "./AllowedModels";
import { choices, configured, entries, hasCodingLimit, modelLabelWithPrice } from "./catalog";
import { classifierList } from "./ClassifierFields";
import { changed, Reasons, type Staging } from "./ConfigViews";
import { ModelDescription } from "./ModelDescription";
import { AddModel, ModelField } from "./ModelField";
import { CHAT_WARNING, CODING_HELP, ModelHelp, modelLabel } from "./ModelHelp";
import { ModelSelection, useCatalogModels, useFallbackLocks } from "./ModelSelection";
import { Replacements } from "./Replacements";
import { jobReasonTargets, move } from "./staging";
import { TiersView } from "./TiersView";
import { READS_AGAIN, useData } from "../../data";

// With the value itself first when the list does not name it, so a select can show what the document holds.
function withValue(options: string[], value: string): string[] {
  return !value || options.includes(value) ? options : [value, ...options];
}

const NO_FALLBACK = "This job has one embedding model and no fallback. Allowing another model won't change the search. If this model is going away, use Models to replace.";
const ORDER = "Use the arrows to change which model tries first. Add a model for Muxxy to try if an earlier model can't run. Each model can appear only once.";

function JobModels({ job, staging: s, offered, profiles }: {
  job: AiModelJob; staging: Staging; offered: string[] | null; profiles: string[];
}) {
  const [open, setOpen] = useState(false);
  const catalog = useCatalogModels();
  const mine: { models?: string[]; profile?: string } = s.document.jobs?.[job.key] ?? {};
  const models = mine.models ?? [];
  const locks = useFallbackLocks(models[1]);
  const fixed = !job.fallback && catalog.get(models[0]);
  const was: string[] = s.original.jobs?.[job.key]?.models ?? [];
  const set = (next: string[]) => s.stage(["jobs", job.key, "models"], next);
  const full = !job.many && models.length >= 1;
  const allAssigned = !!offered?.length && offered.every((name) => models.includes(name));
  const summary = models.length ? models.map((m) => m || "Pick a model").join(" → ") : job.optional ? "Off" : "None set";
  return (
    <Stack gap="xs" p="sm" className="model-block" data-testid={`job-${job.key}`}>
      <Group justify="space-between" gap="xs">
        <Group gap={4} wrap="nowrap">
          <UnstyledButton aria-expanded={open} onClick={() => setOpen(!open)}>
            <Group gap={6} wrap="nowrap" component="span">
              {open ? <IconChevronDown size={16} /> : <IconChevronRight size={16} />}
              <Text component="span" fw={600} size="sm">{job.name}</Text>
            </Group>
          </UnstyledButton>
          <ModelHelp about={job.name}>
            {job.does}{" "}
            {!job.fallback ? NO_FALLBACK : job.many ? ORDER : "Choose one allowed model of the right type."}
            {job.optional && " Remove every model to turn this job off."}
            {job.key === "chatroom" && ` If you change these models: ${CHAT_WARNING}`}
          </ModelHelp>
        </Group>
        <Text size="sm" c="dimmed">{summary}</Text>
      </Group>
      {!job.fallback && <Text size="sm" c="dimmed">{NO_FALLBACK}</Text>}
      {open && <Text size="sm">{job.does}</Text>}
      {open && fixed && <div>
        <Text size="sm">{modelLabelWithPrice(fixed)}</Text>
        <ModelDescription model={fixed} compact />
      </div>}
      {open && job.fallback && <>
        {job.many && <Group gap={4}><Text size="sm" c="dimmed">First choice and fallbacks</Text><ModelHelp about={`Fallback order for ${job.name}`}>{ORDER}</ModelHelp></Group>}
        {models.map((model, i) => {
          const position = number(i + 1);
          const where = `model ${position} of ${job.name}`;
          return (
            <Group key={i} gap="sm" align="center" maw={880}>
              <Text size="sm" fw={600} w={18} ta="right">{position}.</Text>
              <div style={{ flex: "1 1 13rem", minWidth: 0 }}>
                <ModelField
                  label={`Model ${position} of ${job.name}`}
                  value={model}
                  models={offered}
                  assigned={models}
                  changed={was[i] !== model}
                  readOnly={s.readOnly}
                  onChange={(v) => set(models.map((m, j) => (j === i ? v : m)))}
                />
              </div>
              {!s.readOnly && (
                <Group gap={4} wrap="nowrap">
                  {job.many && (
                    <>
                      <Tooltip label="Try it sooner"><ActionIcon variant="default" disabled={i === 0 || locks(i).up} aria-label={`Move ${where} up`} onClick={() => set(move(models, i, i - 1))}><IconArrowUp size={14} /></ActionIcon></Tooltip>
                      <Tooltip label="Try it later"><ActionIcon variant="default" disabled={i === models.length - 1 || locks(i).downOrRemove} aria-label={`Move ${where} down`} onClick={() => set(move(models, i, i + 1))}><IconArrowDown size={14} /></ActionIcon></Tooltip>
                    </>
                  )}
                  <Tooltip label="Remove it"><ActionIcon variant="default" color="red" disabled={(models.length === 1 && !job.optional) || locks(i).downOrRemove} aria-label={`Remove ${where}`} onClick={() => set(models.filter((_, j) => j !== i))}><IconTrash size={14} /></ActionIcon></Tooltip>
                </Group>
              )}
            </Group>
          );
        })}
        {!models.length && <Text size="sm" c={job.optional ? "dimmed" : "red"}>{job.optional ? "None: this job is off" : "None set"}</Text>}
        <Group gap="md" wrap="wrap" align="center">
          {!s.readOnly && !full && !allAssigned && (
            <AddModel label={`Add a model to ${job.name}`} text="Add a model" models={offered} assigned={models}
              onAdd={(name) => set([...models, name])} />
          )}
          {!s.readOnly && allAssigned && <Text size="sm" c="dimmed">This job already uses every allowed model of its type. Allow another model above to add a choice.</Text>}
          {!s.readOnly && !models.length && offered?.length === 0 && <Text size="sm">Allow a model for this job first.</Text>}
          {job.tool && (
            <Group gap={6} wrap="nowrap">
              <Text size="xs" c="dimmed">Runs on</Text>
              <InlineField
                kind="select"
                label={`Profile of ${job.name}`}
                value={mine.profile || null}
                data={withValue(profiles, mine.profile ?? "")}
                display={mine.profile ? <Badge variant="dot" tt="none">{mine.profile}</Badge> : undefined}
                empty="pick a profile"
                changed={changed(s, ["jobs", job.key, "profile"])}
                readOnly={s.readOnly}
                onCommit={(v) => s.stage(["jobs", job.key, "profile"], v ?? "")}
              />
              <ModelHelp about={`Profile of ${job.name}`}>The profile sets which tools the job can use. Only profiles with the required tool appear here.</ModelHelp>
            </Group>
          )}
        </Group>
      </>}
      {job.key === "chatroom" && changed(s, ["jobs", job.key, "models"]) && <Alert color="yellow">{CHAT_WARNING}</Alert>}
      <Reasons reasons={s.reasons(`job:${job.key}`)} />
    </Stack>
  );
}

export function AiModelsView({ staging: s, profileTools, version, resolveEdits }: {
  staging: Staging; profileTools: Record<string, string[]>; version: number; resolveEdits?: () => void;
}) {
  const pageRead = useData(api.aiModels());
  const catalogRead = useData(api.configCatalog());
  const page = pageRead.data;
  const failed = pageRead.error;
  const catalog = catalogRead.data?.read_at ? catalogRead.data : null;
  const allowed: string[] = s.document.allowed ?? [];
  const rows = entries(catalog, allowed);
  const selected = rows.filter((row) => allowed.includes(row.name));
  const profiles = Object.keys(profileTools);
  // The router's own staging: its fields are the document's `router` section.
  const router: Staging = {
    document: s.document.router ?? {},
    original: s.original.router ?? {},
    stage: (path, value) => s.stage(["router", ...path], value),
    reasons: s.reasons,
    readOnly: s.readOnly,
  };

  return (
    <ModelSelection catalog={catalog} selected={selected}>
      {failed && <Text size="sm" c="dimmed">The jobs could not be listed ({failed}). {READS_AGAIN}</Text>}
      {/* With no job rows, a refused save's reasons about jobs would show nowhere: they show here instead. */}
      {!page && <Reasons reasons={jobReasonTargets().flatMap((target) => s.reasons(target))} />}
      <ErrorAlert error={catalogRead.error} retry={false} next={`Muxxy couldn't read the model catalog. ${READS_AGAIN}`} />
      {!!page?.to_replace?.length && <Replacements key={version} allowed={s.original.allowed ?? []}
        rows={page.to_replace.map((row) => ({ ...row, choices: row.choices.filter((m) => configured(catalog, m.provider)) }))}
        readOnly={s.readOnly} resolveEdits={resolveEdits} />}
      {!catalogRead.loading && <AllowedModels staging={s} catalog={catalog} rows={rows} selected={selected} />}
      <SectionTitle>{modelLabel("Models for each job", "Open a job to change its models. The summary shows the order Muxxy tries them. Choose More to read about a model without selecting it. Provider page opens in a new tab when a link is available. Closing a job keeps your edits until you save or discard them.")}</SectionTitle>
      <Paper withBorder>
        {page?.jobs?.map((job) => (
          <JobModels key={job.key} job={job} staging={s} offered={catalog ? choices(selected, job.catalog) : null}
            profiles={profiles.filter((name) => !job.tool || (profileTools[name] ?? []).includes(job.tool))} />
        ))}
      </Paper>
      <SectionTitle>{modelLabel("Coding tiers and classifiers", `Classifiers choose a tier for each task. Allow models above before adding them here. ${CODING_HELP}`)}</SectionTitle>
      <TiersView staging={router} profiles={profiles} models={catalog ? choices(selected.filter(hasCodingLimit), "completions") : null}
        classifiers={catalog ? classifierList(selected) : { engines: null, error: catalogRead.error }} />
    </ModelSelection>
  );
}
