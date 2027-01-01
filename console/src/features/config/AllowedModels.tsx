import { useId, useState } from "react";
import { Button, Checkbox, Group, Paper, Stack, Switch, Table, Text, TextInput, UnstyledButton } from "@mantine/core";
import { IconChevronDown, IconChevronRight, IconSearch } from "@tabler/icons-react";
import { SectionTitle } from "../../components/ui";
import { dateTimeWithZone, modelRate, moneyAsSet, number } from "../../display";
import type { ModelCatalog, ModelKind } from "./api";
import { choices, configured, deprecation, hasCodingLimit, KINDS, lostKinds, providerName, TYPES, uses, type Entry } from "./catalog";
import { Reasons, type Staging } from "./ConfigViews";
import { ModelDescription } from "./ModelDescription";
import { CODING_HELP, ModelHelp, modelLabel, PRICE_HELP } from "./ModelHelp";
import { useModelSelection } from "./ModelSelection";
import { ProviderModels } from "./ProviderModels";
import { ReassignModel } from "./ReassignModel";
import { UnavailableProvider } from "./UnavailableProvider";
import "./models.css";
import { Notice } from "../../components/Notice";

const VOICE = "This provider has all your allowed voice models. Muxxy needs at least one, even when Talk with Muxxy is off.";
const NEED: Record<ModelKind, string> = {
  completions: "text model", embedding: "embedding model", speech: "voice model", classification: "classifier",
};

function status({ listed, selectable }: Entry, catalog: ModelCatalog | null): string {
  if (!catalog) return "Waiting for the gateway's list";
  if (!listed) return selectable ? "Custom classifier" : "Not in the gateway's list";
  if (listed.standing === "retired") return "Retired";
  if (!selectable) return "Unavailable";
  return deprecation(listed, catalog);
}

function AddName({ engine, allowed, add }: { engine?: string; allowed: string[]; add: (name: string) => void }) {
  const [draft, setDraft] = useState("");
  const name = (engine ? `${engine}:` : "") + draft.trim();
  const label = engine ? `Model for ${engine}` : "Model name";
  return (
    <Group gap="xs" p="sm" align="flex-end" component="form"
      onSubmit={(event) => {
        event.preventDefault();
        if (!draft.trim() || allowed.includes(name)) return;
        add(name);
        setDraft("");
      }}>
      <TextInput size="sm" label={label} value={draft} placeholder={engine ? "Type its name" : "engine:model or engine"}
        onChange={(e) => setDraft(e.currentTarget.value)} />
      <Button type="submit" variant="default" disabled={!draft.trim() || allowed.includes(name)}>Allow model</Button>
      <ModelHelp about={label}>
        {engine ? `The gateway can't list models for ${engine}. Type the model name exactly. Only classifiers can use it.` :
          "Type the full name to draft a change. You can save once Muxxy has a complete catalog."}
      </ModelHelp>
    </Group>
  );
}

// at: when Muxxy last read the gateway's list, as the page read it at `asOf`. The page does not hear of a read that
// finds the list the same, so the list's age is the one it had then.
function LastRead({ at, asOf }: { at: string; asOf: number }) {
  if (asOf - Date.parse(at) <= 86_400_000) return null;
  return <Notice tone="warning">Muxxy last read the gateway's list on {dateTimeWithZone(at)}. Prices and availability may have changed.</Notice>;
}

function ModelRow({ row, showDescription, catalog, jobs, checked, readOnly, toggle }: {
  row: Entry; showDescription: boolean; catalog: ModelCatalog | null; jobs: string[]; checked: boolean; readOnly?: boolean; toggle: () => void;
}) {
  const { name, listed, kinds } = row;
  const label = listed && !listed.model
    ? `${name.split("-").map(providerName).join(" ")} default: ${listed.default_model ?? "model name unavailable"}` : name;
  const state = status(row, catalog);
  const statusId = useId();
  const warning = checked && !!deprecation(listed, catalog);
  const work = kinds.map((kind) => TYPES[kind]).join(" · ");
  const input = modelRate(listed, "input_per_1m");
  const output = modelRate(listed, "output_per_1m");
  const missingLimit = row.selectable && kinds.includes("completions") && !hasCodingLimit(row);
  return (
    <Table.Tr className="model-row" data-deprecated={warning || undefined}>
      <Table.Td>
        <Group gap={4} wrap="nowrap">
          <Checkbox label={label} checked={checked} onChange={toggle} disabled={readOnly || (!row.selectable && !checked)}
            color={warning ? "red.8" : undefined} aria-describedby={state ? statusId : undefined} />
          <ModelHelp about={name}>
            {listed?.default_model && `This follows the engine's default, currently ${listed.default_model}. An update can change it. `}
            {!catalog ? "Muxxy can check this name once the gateway's model list arrives." :
              listed?.standing === "retired" ? "The provider no longer runs this model. You can't add it back after removal." :
              !row.selectable ? "Keep this model where you already use it, or choose another. You can't give it to a new job." :
              missingLimit ? "This model has no verified output limit, so coding tiers can't use it. You can still allow it for the work listed here." :
              "Checking this model makes it a choice for the work listed here. It won't change the model a job runs."}
            {jobs.length > 0 && ` Used by: ${jobs.join(", ")}.`}
            {jobs.length > 0 && catalog && !kinds.includes("embedding") && " Uncheck it to pick a replacement for every use."}
            {kinds.includes("embedding") && " Use Models to replace when the search model is going away."}
          </ModelHelp>
        </Group>
      </Table.Td>
      {showDescription && <Table.Td><ModelDescription model={listed} /></Table.Td>}
      <Table.Td c="dimmed">{work}</Table.Td>
      <Table.Td><span className="model-column">Input cost</span>{input === null ? "—" : moneyAsSet(input, 2)}</Table.Td>
      <Table.Td><span className="model-column">Output cost</span>{output === null ? "—" : moneyAsSet(output, 2)}</Table.Td>
      <Table.Td>
        {state && <Text id={statusId} size="sm" fw={600}>{state}</Text>}
        {missingLimit && <Text size="sm">Not for coding: no verified output limit.</Text>}
        {jobs.length > 0 && <Text size="sm" c="dimmed">{jobs.join(", ")}</Text>}
      </Table.Td>
    </Table.Tr>
  );
}

function blocked(selected: Entry[], removed: Set<string>, usage: Map<string, string[]>): string[] {
  const reasons = lostKinds(selected, removed).map((kind) => `Muxxy needs at least one ${NEED[kind]}. Leave one on.`);
  const jobs = [...new Set([...removed].flatMap((name) => usage.get(name) ?? []))];
  if (jobs.length) reasons.push(`Still in use by ${jobs.join(", ")}. Change those assignments first.`);
  return reasons;
}

// Provider switches reflect the draft list. Opening an empty provider shows the
// choices without granting access to any of them on the person's behalf.
export function AllowedModels({ staging: s, catalog, readAt, rows, selected }: {
  staging: Staging; catalog: ModelCatalog | null; readAt: number | null; rows: Entry[]; selected: Entry[];
}) {
  const [query, setQuery] = useState("");
  const [kind, setKind] = useState<ModelKind | null>(null);
  const [open, setOpen] = useState<string[]>([]);
  const [notice, setNotice] = useState<{ provider: string; names?: Set<string> } | null>(null);
  const select = useModelSelection();
  const allowed: string[] = s.document.allowed ?? [];
  const usage = uses(s.document);
  const [reassign, setReassign] = useState<{ model: string; draft: Staging["document"] } | null>(null);
  const search = query.trim().toLowerCase();
  const filtered = !!search || !!kind;
  const providers = new Set(rows.map((row) => row.provider));
  const custom = catalog?.engines.filter((e) => !e.lists_models && e.engine !== "none") ?? [];
  custom.forEach((e) => providers.add(e.provider));

  function stage(next: string[]) {
    setNotice(null);
    // Checking and then clearing a model must not leave a change of order.
    const original: string[] = s.original.allowed ?? [];
    s.stage(["allowed"], [...original.filter((name) => next.includes(name)), ...next.filter((name) => !original.includes(name))]);
  }

  function allow(names: string[]) {
    select(names, () => stage([...allowed, ...names]));
  }

  function remove(provider: string, names: Set<string>) {
    if (blocked(selected, names, usage).length) {
      setNotice({ provider, names });
      return;
    }
    stage(allowed.filter((name) => !names.has(name)));
  }

  function toggleModel(row: Entry) {
    if (!allowed.includes(row.name)) return allow([row.name]);
    if (catalog && usage.has(row.name) && !s.document.jobs?.similar_goals?.models?.includes(row.name)) {
      setNotice(null);
      return setReassign({ model: row.name, draft: s.document });
    }
    remove(row.provider, new Set([row.name]));
  }

  const blocks = [...providers].sort().map((provider) => {
    const label = providerName(provider);
    const all = rows.filter((row) => row.provider === provider);
    const engines = custom.filter((e) => e.provider === provider && (!kind || kind === "classification") && `${provider} ${e.engine} classifier`.toLowerCase().includes(search));
    const listed = all.filter((row) => (!kind || row.kinds.includes(kind)) &&
      [label, provider, row.name, row.listed?.default_model, status(row, catalog), row.listed?.standing,
        ...row.kinds.map((k) => TYPES[k]), row.listed?.description].join(" ").toLowerCase().includes(search));
    if (!listed.length && !engines.length) return null;
    const names = new Set(all.map((row) => row.name));
    const selections = selected.filter((row) => names.has(row.name));
    if (catalog && provider !== "Unlisted" && !configured(catalog, provider)) {
      return <UnavailableProvider key={provider} label={label} setup={catalog.provider_setup?.[provider]}
        selections={selections.map((row) => row.name)} total={all.length} readOnly={s.readOnly} />;
    }
    const count = selections.length;
    const expanded = filtered || open.includes(provider);
    const add = all.filter((row) => row.selectable && !allowed.includes(row.name)).map((row) => row.name);
    const toggle = () => setOpen(expanded ? open.filter((p) => p !== provider) : [...open, provider]);
    const reason = notice?.provider === provider && notice.names ? blocked(selected, notice.names, usage) : [];
    function switchProvider() {
      if (count) return remove(provider, names);
      if (!open.includes(provider)) setOpen([...open, provider]);
      setNotice({ provider });
    }
    return (
      <div key={provider} className="model-block" role="group" aria-label={label}>
        <Group justify="space-between" p="sm" gap="xs">
          <Group gap="xs">
            <UnstyledButton aria-expanded={expanded} onClick={toggle} disabled={filtered} aria-label={`${expanded ? "Collapse" : "Expand"} ${label}`}>
              <Group gap={6} component="span" wrap="nowrap">
                {expanded ? <IconChevronDown size={16} /> : <IconChevronRight size={16} />}
                <Text fw={600} component="span" size="sm">{label}</Text>
              </Group>
            </UnstyledButton>
            <Text size="sm" c="dimmed">{number(count)} of {number(all.length)}</Text>
          </Group>
          <Group gap="sm">
            <Group gap={2}>
              <Button variant="subtle" size="compact-sm" disabled={s.readOnly || !add.length} onClick={() => allow(add)}>Select all</Button>
              <Button variant="subtle" size="compact-sm" disabled={s.readOnly || !count} onClick={() => remove(provider, names)}>Deselect all</Button>
              <ModelHelp about={`Select or clear all ${label} models`}>
                Select all allows every available model from this provider, even those a filter hides. Deselect all clears them together.
                Move their jobs first and keep a usable model of each type.
              </ModelHelp>
            </Group>
            <Group gap={4}>
              <Switch role="switch" aria-label={`Allow ${label}`} checked={count > 0} disabled={s.readOnly} onChange={switchProvider} />
              <ModelHelp about={`${label} provider`}>
                Choose at least one model to turn this provider on. Turning it off clears all its models, including those a filter hides.
                {" "}{blocked(selected, names, usage).join(" ")}
              </ModelHelp>
            </Group>
          </Group>
        </Group>
        {lostKinds(selected, names).includes("speech") && <Text size="sm" px="sm" pb="sm">{VOICE}</Text>}
        <Reasons reasons={reason} />
        {expanded && <>
          {!count && !s.readOnly && notice?.provider === provider && !notice.names && (
            <Notice tone="info" mx="sm" mb="sm" withCloseButton closeButtonLabel="Dismiss" onClose={() => setNotice(null)}>
              To turn on {label}, {listed.length ? "check a model below or press Select all." : "enter a classifier name below."}
            </Notice>
          )}
          {!!listed.length && <ProviderModels provider={label} rows={listed}>
            {(row, showDescription) => (
              <ModelRow key={row.name} row={row} showDescription={showDescription} catalog={catalog} jobs={usage.get(row.name) ?? []}
                checked={allowed.includes(row.name)} readOnly={s.readOnly} toggle={() => toggleModel(row)} />
            )}
          </ProviderModels>}
          {engines.map(({ engine }) => s.readOnly ? <Text p="sm" size="sm" key={engine}>{engine} takes a custom classifier name.</Text> :
            <AddName key={engine} engine={engine} allowed={allowed} add={(name) => allow([name])} />)}
        </>}
      </div>
    );
  });

  return (
    <section className="model-section" aria-label="Allowed models">
      {reassign?.draft === s.document && catalog && !s.readOnly && (
        <ReassignModel model={reassign.model} staging={s} catalog={catalog} jobs={usage.get(reassign.model) ?? []}
          onClose={() => setReassign(null)} />
      )}
      <SectionTitle right={<Group gap={4} wrap="nowrap">
        <TextInput type="search" aria-label="Search models or providers" placeholder="Search models or providers" leftSection={<IconSearch size={16} />}
          value={query} onChange={(e) => setQuery(e.currentTarget.value)} />
        <ModelHelp about="Search models or providers">Search by name, description, type or status. Search opens matching providers. It does not limit what Select all or Deselect all changes.</ModelHelp>
      </Group>}>
        {modelLabel("Allowed models", `Check a model to let jobs of its type use it. Open a gray provider to see what setup it needs. Muxxy asks before you select a deprecated model, even with Select all. ${CODING_HELP} Uncheck a model in use to pick a replacement. For search embeddings, use Models to replace.`)}
      </SectionTitle>
      <Stack gap="sm">
        {catalog?.read_at && readAt && <LastRead at={catalog.read_at} asOf={readAt} />}
        {catalog ? <>
          <Group gap={6}>
            <Button size="compact-sm" variant={!kind ? "light" : "default"} aria-pressed={!kind} onClick={() => setKind(null)}>All types</Button>
            {KINDS.map((k) => (
              <Button key={k} size="compact-sm" variant={kind === k ? "light" : "default"} aria-pressed={kind === k}
                onClick={() => setKind(k === kind ? null : k)}>{TYPES[k]} {number(choices(selected, k).length)}</Button>
            ))}
            <ModelHelp about="Model types and counts">
              Text models write replies. Embeddings find goals by meaning. Voice handles speech. Classifiers pick a coding tier.
              Counts cover usable selections across all providers. A model can count for several types. Retired models don't count.
            </ModelHelp>
          </Group>
          <Text size="sm" c="dimmed">Keep at least one usable model of each type. A model can serve more than one type.</Text>
          {KINDS.filter((k) => !choices(selected, k).length).map((k) => <Notice key={k} tone="warning">No usable {NEED[k]} selected. Allow a replacement.</Notice>)}
        </> : <>
          <Notice tone="warning">Muxxy needs the gateway's model list to check changes. You can draft names now and save once the list arrives.</Notice>
          {!s.readOnly && <AddName allowed={allowed} add={(name) => stage([...allowed, name])} />}
        </>}
        {blocks.some(Boolean) ? <Paper withBorder>{blocks}</Paper> : filtered && (
          <Group><Text size="sm">No matches.</Text><Button variant="default" size="xs" onClick={() => { setQuery(""); setKind(null); }}>Clear filters</Button></Group>
        )}
        <Reasons reasons={s.reasons("allowed")} />
        <Group justify="space-between" gap="xs">
          <Text size="sm" c="dimmed">Every job, tier and classifier below picks from these models.</Text>
          {modelLabel("Prices per 1M tokens", PRICE_HELP)}
        </Group>
      </Stack>
    </section>
  );
}
