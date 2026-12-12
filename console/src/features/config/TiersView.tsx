import { ActionIcon, Badge, Button, Card, Code, Group, MultiSelect, SimpleGrid, Stack, Text, Tooltip } from "@mantine/core";
import { IconArrowDown, IconArrowUp, IconPlus, IconTrash } from "@tabler/icons-react";
import { InlineField } from "../../components/InlineField";
import { Facts, SubTitle } from "../../components/ui";
import { useState } from "react";
import { allowedClassifierList, classifierChoices, ClassifierFields, type ClassifierList } from "./ClassifierFields";
import { changed, Reasons, stageOptional, type Staging } from "./ConfigViews";
import { RemovedRows } from "./RemovedRows";
import { getIn, joinCandidate, move, setIn, splitCandidate } from "./staging";

const THINKING = ["off", "minimal", "low", "medium", "high", "max"];
const ON_EXHAUSTED = [
  { value: "escalate", label: "Try the next tier up" },
  { value: "fail", label: "Fail the task" },
];

// With the value itself first when the list does not name it, so a select can show what the document holds.
function withValue(options: string[], value: string): string[] {
  return !value || options.includes(value) ? options : [value, ...options];
}

// The router: its classifier, default tier, what happens when a tier is used up, and each tier with its
// description, thinking level and candidates, which are a harness profile and a model each, in the order
// the run loop tries them. classifiers: the engines and models the classifier is picked from; until it is
// given, the list is still loading. models: the models a harness run can use. Each tier and the classifiers
// have their own allowed list, and pick only from it.
export function TiersView({ staging: s, profiles, models, classifiers }: { staging: Staging; profiles: string[]; models: string[]; classifiers?: ClassifierList }) {
  const router = s.document;
  const tiers: any[] = router.tiers ?? [];
  const classifier: Record<string, any> = router.classifier ?? {};
  // The tiers removed here, each with the place it had. A rename also takes a name out of the document, so a
  // removal is remembered when it is made, not read back from the documents. One counts only while the active
  // version still has the tier and the staged document does not: a save or a discard ends it.
  const [gone, setGone] = useState<{ tier: any; index: number }[]>([]);
  const has = (list: any[] | undefined, name: string) => (list ?? []).some((t) => t.name === name);
  const removedTiers = gone
    .filter((g) => has(s.original.tiers, g.tier.name) && !has(tiers, g.tier.name))
    .map((g) => ({
      name: g.tier.name,
      restore: () => {
        const next = [...tiers];
        next.splice(Math.min(g.index, next.length), 0, g.tier);
        s.stage(["tiers"], next);
        setGone((all) => all.filter((x) => x !== g));
      },
    }));
  // Every classifier in the order tried: the first is the classifier's own engine and model, the rest its
  // fallbacks, tried when the one before cannot answer. One list, numbered from the one tried first: shown as a
  // classifier and a separate list of fallbacks, "1." named the second one tried.
  const fallbacks: Record<string, any>[] = Array.isArray(classifier.fallbacks) ? classifier.fallbacks : [];
  const tried: Record<string, any>[] = [
    { ...(typeof classifier.engine === "string" ? { engine: classifier.engine } : {}), ...(typeof classifier.model === "string" ? { model: classifier.model } : {}) },
    ...fallbacks,
  ];
  // Writes the list back: its first as the classifier's engine and model, the rest as its fallbacks. The
  // classifier's own settings (confidence, timeout) stay with the classifier whichever model is first.
  const stageTried = (next: Record<string, any>[]) => {
    const kept = { ...classifier };
    delete kept.engine;
    delete kept.model;
    delete kept.fallbacks;
    const [first = {}, ...rest] = next;
    const top = {
      ...kept,
      ...(first.engine ? { engine: first.engine } : {}),
      ...(first.model ? { model: first.model } : {}),
      ...(rest.length ? { fallbacks: rest } : {}),
    };
    s.stage(["classifier"], Object.keys(top).length ? top : undefined);
  };
  const setTried = (i: number, fields: Record<string, unknown>) =>
    stageTried(tried.map((t, j) => {
      if (j !== i) return t;
      const next = { ...t };
      for (const [key, value] of Object.entries(fields)) {
        if (value === null || value === undefined || value === "") delete next[key];
        else next[key] = value;
      }
      return next;
    }));
  // Where each one's fields are in the document, to mark a change not saved yet.
  const pathOf = (i: number, field: string) => (i === 0 ? ["classifier", field] : ["classifier", "fallbacks", i - 1, field]);
  const classifierAllowed: string[] = Array.isArray(router.allowed) ? router.allowed : [];
  const offeredClassifiers: ClassifierList = allowedClassifierList(classifiers ?? { engines: null, error: null }, classifierAllowed);
  const exhausted = router.on_exhausted ?? "fail";
  // A new tier goes last, the hardest work's place, named so no two share a name, with nothing to try yet:
  // the save is refused until it has a candidate, and says so on its card.
  const addTier = () => {
    const names = new Set(tiers.map((t) => t.name));
    let n = tiers.length + 1;
    while (names.has(`tier-${n}`)) n += 1;
    s.stage(["tiers"], [...tiers, { name: `tier-${n}`, description: "", thinking: "medium", models: [] }]);
  };
  return (
    <>
      <Text size="sm" c="dimmed" mb="md" maw={860}>
        Tiers go from the easiest work to the hardest. Muxxy tries a task on its tier's models in the order listed.
      </Text>
      <Facts
        items={[
          [
            "Classifier models, in the order tried",
            <Stack gap={6} data-testid="classifier-models">
              {tried.map((t, i) => (
                <Group key={i} gap="sm" wrap="wrap" align="center" data-testid={`classifier-${i}`}>
                  <Text size="sm" fw={600} w={18} ta="right">{i + 1}.</Text>
                  <ClassifierFields
                    engine={typeof t.engine === "string" ? t.engine : ""}
                    model={typeof t.model === "string" ? t.model : ""}
                    list={offeredClassifiers}
                    engineChanged={changed(s, pathOf(i, "engine"))}
                    modelChanged={changed(s, pathOf(i, "model"))}
                    readOnly={s.readOnly}
                    onEngine={(engine, model) => setTried(i, { engine, model })}
                    onModel={(model) => setTried(i, { model })}
                  />
                  {!s.readOnly && (
                    <Group gap={4} wrap="nowrap">
                      <Tooltip label="Try it sooner"><ActionIcon variant="default" disabled={i === 0} aria-label={`Move classifier ${i + 1} up`} onClick={() => stageTried(move(tried, i, i - 1))}><IconArrowUp size={14} /></ActionIcon></Tooltip>
                      <Tooltip label="Try it later"><ActionIcon variant="default" disabled={i === tried.length - 1} aria-label={`Move classifier ${i + 1} down`} onClick={() => stageTried(move(tried, i, i + 1))}><IconArrowDown size={14} /></ActionIcon></Tooltip>
                      <Tooltip label="Remove it"><ActionIcon variant="default" color="red" disabled={tried.length === 1} aria-label={`Remove classifier ${i + 1}`} onClick={() => stageTried(tried.filter((_, j) => j !== i))}><IconTrash size={14} /></ActionIcon></Tooltip>
                    </Group>
                  )}
                </Group>
              ))}
              <Group gap="md" wrap="wrap" align="center">
                {!s.readOnly && (
                  <Button variant="default" size="xs" leftSection={<IconPlus size={14} />} onClick={() => stageTried([...tried, {}])}>
                    Add a classifier
                  </Button>
                )}
                <Group gap={6} wrap="nowrap">
                  <Text size="xs" c="dimmed">Confidence at least</Text>
                  <InlineField kind="number" label="Classifier minimum confidence" value={classifier.min_confidence ?? null} min={0} max={1} step={0.05} decimalScale={2} allowEmpty empty="any" changed={changed(s, ["classifier", "min_confidence"])} readOnly={s.readOnly} onCommit={(v) => { const next = { ...classifier }; if (v === null || v === undefined) delete next.min_confidence; else next.min_confidence = v; s.stage(["classifier"], Object.keys(next).length ? next : undefined); }} />
                </Group>
              </Group>
              <MultiSelect
                aria-label="Allowed classifier models"
                data={[...new Set([...classifierChoices(classifiers?.engines ?? null), ...classifierAllowed])]}
                value={classifierAllowed}
                onChange={(next) => s.stage(["allowed"], next)}
                searchable
                readOnly={s.readOnly}
                placeholder={s.readOnly ? undefined : "Allowed classifier models"}
                nothingFoundMessage="No classifier by that name"
                data-testid="classifier-allowed"
              />
              <Reasons reasons={s.reasons("classifier:allowed")} />
              <Reasons reasons={s.reasons("classifier")} />
            </Stack>,
            // What the row is for: these models decide which models run every task, and nothing on the page said so.
            "Before a task runs, the first of these reads it and picks the tier that fits. The tier decides which models do the work. When Muxxy cannot reach it, the next one tries, and so on down the list. When none can, the task runs on the default tier. When the one that answers is less sure than the confidence set here, the task goes one tier up. Each must be on a different provider from the ones above it, so one outage cannot stop two.",
          ],
          [
            "Default tier",
            <InlineField
              kind="select"
              label="Default tier"
              value={router.default_tier ?? null}
              data={withValue(tiers.map((t) => t.name), router.default_tier ?? "")}
              empty="none"
              changed={changed(s, ["default_tier"])}
              reasons={s.reasons("default_tier")}
              readOnly={s.readOnly}
              onCommit={(v) => stageOptional(s, ["default_tier"], v)}
            />,
            "The tier a task runs on when no classifier can place it.",
          ],
          [
            "When every model in a tier has failed",
            <InlineField
              kind="select"
              label="When every model in a tier has failed"
              value={exhausted}
              data={ON_EXHAUSTED.some((o) => o.value === exhausted) ? ON_EXHAUSTED : [{ value: exhausted, label: exhausted }, ...ON_EXHAUSTED]}
              changed={changed(s, ["on_exhausted"])}
              reasons={s.reasons("on_exhausted")}
              readOnly={s.readOnly}
              onCommit={(v) => s.stage(["on_exhausted"], v ?? undefined)}
            />,
            "Whether a task moves up a tier or fails once every model in its tier has failed.",
          ],
        ]}
      />
      <SimpleGrid cols={{ base: 1, md: 2 }} mt="lg">
        {tiers.map((tier, index) => (
          <TierCard key={`${index}-${tier.name}`} staging={s} tier={tier} index={index} count={tiers.length} profiles={profiles} models={models} onRemoved={(removed, at) => setGone((all) => [...all.filter((g) => g.tier.name !== removed.name), { tier: removed, index: at }])} />
        ))}
      </SimpleGrid>
      {!s.readOnly && removedTiers.length > 0 && <div style={{ marginTop: 16 }}><RemovedRows what="tier" rows={removedTiers} /></div>}
      {tiers.length === 0 && (
        <Text size="sm" c="dimmed" mt="md" data-testid="no-tiers">
          No tiers yet, so no task can run. Add a tier, give it a model, and make it the default tier.
        </Text>
      )}
      {!s.readOnly && (
        <Button mt="md" variant="default" leftSection={<IconPlus size={16} />} onClick={addTier}>Add a tier</Button>
      )}
    </>
  );
}

function TierCard({ staging: s, tier, index, count, profiles, models, onRemoved }: { staging: Staging; tier: any; index: number; count: number; profiles: string[]; models: string[]; onRemoved?: (tier: any, index: number) => void }) {
  const all: any[] = s.document.tiers ?? [];
  const isDefault = s.document.default_tier === tier.name;
  // Moving a tier changes which is easier and which harder: one staged change, the list in its new order.
  const moveTier = (to: number) => s.stage(["tiers"], move(all, index, to));
  const removeTier = () => {
    s.stage(["tiers"], all.filter((_, i) => i !== index));
    onRemoved?.(tier, index);
  };
  const candidates: string[] = tier.models ?? [];
  const allowed: string[] = Array.isArray(tier.allowed) ? tier.allowed : [];
  const offered = models.filter((m) => allowed.includes(m));
  const path = ["tiers", index];
  const setCandidates = (next: string[]) => s.stage([...path, "models"], next);
  const original: string[] = getIn(s.original, [...path, "models"]) ?? [];
  // The candidates removed here, each with its place, to put back. One counts while the active version has
  // more of that candidate than the staged tier does.
  const [goneCandidates, setGoneCandidates] = useState<{ candidate: string; index: number }[]>([]);
  const times = (list: string[], candidate: string) => list.filter((c) => c === candidate).length;
  const removedCandidates = goneCandidates
    .filter((g, i, every) => every.slice(0, i + 1).filter((x) => x.candidate === g.candidate).length <= times(original, g.candidate) - times(candidates, g.candidate))
    .map((g) => ({
      name: g.candidate,
      restore: () => {
        const next = [...candidates];
        next.splice(Math.min(g.index, next.length), 0, g.candidate);
        setCandidates(next);
        setGoneCandidates((every) => every.filter((x) => x !== g));
      },
    }));
  const removeCandidate = (i: number) => {
    setGoneCandidates((every) => [...every, { candidate: String(candidates[i]), index: i }]);
    setCandidates(candidates.filter((_, j) => j !== i));
  };
  // Where this tier's refused-save reasons are targeted (see reasonTarget).
  const at = `tier:${tier.name}`;
  // A rename is one staged change: the tier's name, and the default tier when it named this one.
  const rename = (value: string) => {
    const name = value.trim();
    if (!name) return "A tier needs a name";
    if (name === tier.name) return null;
    const tiers: any[] = s.document.tiers ?? [];
    if (tiers.some((t, i) => i !== index && t.name === name)) return `Another tier is named ${name}`;
    let next = setIn(s.document, [...path, "name"], name);
    if (s.document.default_tier === tier.name) next = setIn(next, ["default_tier"], name);
    s.stage([], next);
    return null;
  };
  return (
    <Card withBorder padding="lg" data-testid={`tier-${tier.name}`}>
      {/* Every card has the same rows, whatever its badges: what it is and its controls, then its name and
          thinking level. A name beside the badges sat a row higher in a card with one badge than with two. */}
      <Group justify="space-between" align="center" mb={6} wrap="nowrap" mih={28}>
        <Group gap="xs" wrap="nowrap" data-testid={`tier-marks-${tier.name}`}>
          <Badge variant="light" radius="sm">Tier {index + 1}</Badge>
          {isDefault && <Badge variant="light" color="indigo" radius="sm" tt="none">Default</Badge>}
          {getIn(s.original, ["tiers"])?.every((t: any) => t.name !== tier.name) && <Badge size="xs" color="yellow" variant="light" tt="none">not saved</Badge>}
        </Group>
        {!s.readOnly && (
          <Group gap={4} wrap="nowrap" data-testid={`tier-controls-${tier.name}`}>
            <Tooltip label="Easier work: move this tier earlier">
              <ActionIcon variant="subtle" color="gray" size="sm" disabled={index === 0} aria-label={`Move ${tier.name} earlier`} onClick={() => moveTier(index - 1)}>
                <IconArrowUp size={14} />
              </ActionIcon>
            </Tooltip>
            <Tooltip label="Harder work: move this tier later">
              <ActionIcon variant="subtle" color="gray" size="sm" disabled={index === count - 1} aria-label={`Move ${tier.name} later`} onClick={() => moveTier(index + 1)}>
                <IconArrowDown size={14} />
              </ActionIcon>
            </Tooltip>
            <Tooltip label={isDefault ? "This is the default tier: make another tier the default before removing it" : "Remove this tier"} multiline maw={260}>
              <ActionIcon variant="subtle" color="red" size="sm" disabled={isDefault} aria-label={`Remove ${tier.name}`} onClick={removeTier}>
                <IconTrash size={14} />
              </ActionIcon>
            </Tooltip>
          </Group>
        )}
      </Group>
      <Group justify="space-between" align="center" mb="xs" wrap="nowrap">
        <Group gap="xs" wrap="nowrap">
          <InlineField
            kind="text"
            label={`Name of tier ${index + 1}`}
            value={tier.name ?? ""}
            display={<Text fw={650}>{tier.name}</Text>}
            changed={changed(s, [...path, "name"])}
            readOnly={s.readOnly}
            onCommit={rename}
          />
        </Group>
        <InlineField
          kind="select"
          label={`Thinking of ${tier.name}`}
          value={tier.thinking ?? null}
          data={withValue(THINKING, tier.thinking ?? "")}
          clearable
          display={tier.thinking ? <Badge variant="outline" tt="none">thinking {tier.thinking}</Badge> : undefined}
          empty="no thinking level"
          changed={changed(s, [...path, "thinking"])}
          reasons={s.reasons(`${at}:thinking`)}
          readOnly={s.readOnly}
          onCommit={(v) => stageOptional(s, [...path, "thinking"], v)}
        />
      </Group>
      <InlineField
        kind="textarea"
        label={`Description of ${tier.name}`}
        value={tier.description ?? ""}
        empty="No description yet. The classifier uses it to send tasks to this tier."
        display={tier.description ? <Text size="sm" c="dimmed" style={{ whiteSpace: "pre-wrap" }}>{tier.description}</Text> : undefined}
        changed={changed(s, [...path, "description"])}
        readOnly={s.readOnly}
        onCommit={(v) => stageOptional(s, [...path, "description"], v.trim())}
      />
      <SubTitle mt="md">Allowed models</SubTitle>
      <MultiSelect
        aria-label={`Allowed models of ${tier.name}`}
        data={[...new Set([...models, ...allowed])]}
        value={allowed}
        onChange={(next) => s.stage([...path, "allowed"], next)}
        searchable
        readOnly={s.readOnly}
        placeholder={s.readOnly ? undefined : "Add a model"}
        nothingFoundMessage="No model by that name"
        w="100%"
        maw={{ base: "100%", sm: 860 }}
        data-testid={`tier-allowed-${tier.name}`}
      />
      <Reasons reasons={s.reasons(`${at}:allowed`)} />
      <SubTitle mt="md">Coding models, in the order tried</SubTitle>
      <Stack gap={6}>
        {candidates.map((candidate, i) => {
          const { profile, model } = splitCandidate(String(candidate));
          const was = original[i] === undefined ? null : splitCandidate(String(original[i]));
          const replace = (next: string) => setCandidates(candidates.map((m, j) => (j === i ? next : m)));
          const where = `coding model ${i + 1} in ${tier.name}`;
          return (
            <Stack key={i} gap={2}>
              <Group gap="xs" wrap="nowrap" align="center">
                <Text size="sm" c="dimmed" w={18}>{i + 1}.</Text>
                <div style={{ flex: "0 0 auto", minWidth: 0 }}>
                <InlineField
                  kind="select"
                  label={`Profile for ${where}`}
                  value={profile || null}
                  data={withValue(profiles, profile)}
                  display={profile ? <Badge variant="dot" tt="none">{profile}</Badge> : undefined}
                  empty="pick a profile"
                  changed={was?.profile !== profile}
                  reasons={s.reasons(`${at}:candidate:${i}:profile`)}
                  readOnly={s.readOnly}
                  onCommit={(v) => replace(joinCandidate(v ?? "", model))}
                />
                </div>
                <div style={{ flex: "1 1 0", minWidth: 0, overflow: "hidden" }}>
                <InlineField
                  kind="select"
                  searchable
                  label={`Model ${i + 1} in ${tier.name}`}
                  value={model || null}
                  data={withValue(offered, model)}
                  // One line, cut with "…" where the card is narrow, and whole on hover: a long name ran under
                  // the row's buttons.
                  display={model ? <Tooltip label={model}><Code style={{ display: "block", whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis", maxWidth: "100%" }}>{model}</Code></Tooltip> : undefined}
                  empty="pick a model"
                  changed={was?.model !== model}
                  reasons={s.reasons(`${at}:candidate:${i}:model`)}
                  readOnly={s.readOnly}
                  onCommit={(v) => replace(joinCandidate(profile, v ?? ""))}
                />
                </div>
                {!s.readOnly && (
                  <Group gap={0} wrap="nowrap" ml="auto">
                    <ActionIcon variant="subtle" color="gray" aria-label={`Move ${where} up`} disabled={i === 0} onClick={() => setCandidates(move(candidates, i, i - 1))}><IconArrowUp size={16} /></ActionIcon>
                    <ActionIcon variant="subtle" color="gray" aria-label={`Move ${where} down`} disabled={i === candidates.length - 1} onClick={() => setCandidates(move(candidates, i, i + 1))}><IconArrowDown size={16} /></ActionIcon>
                    <ActionIcon variant="subtle" color="red" aria-label={`Remove ${where}`} onClick={() => removeCandidate(i)}><IconTrash size={16} /></ActionIcon>
                  </Group>
                )}
              </Group>
              <Reasons reasons={s.reasons(`${at}:candidate:${i}`)} />
            </Stack>
          );
        })}
        <Reasons reasons={s.reasons(`${at}:candidates`)} />
        {original.length > candidates.length && <Badge size="xs" color="yellow" variant="light" tt="none">not saved: {original.length - candidates.length} removed</Badge>}
        {!s.readOnly && <RemovedRows compact what={`coding model of ${tier.name}`} testId={`candidate of ${tier.name}`} rows={removedCandidates} />}
      </Stack>
      {!s.readOnly && (
        <Group mt="sm">
          <Button size="xs" variant="light" leftSection={<IconPlus size={14} />} onClick={() => setCandidates([...candidates, joinCandidate(profiles[0] ?? "", "")])}>
            Add a coding model to {tier.name}
          </Button>
        </Group>
      )}
      <Stack mt="sm" gap={4}>
        <Reasons reasons={s.reasons(at)} />
      </Stack>
    </Card>
  );
}
