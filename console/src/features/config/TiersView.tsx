import { ActionIcon, Badge, Button, Card, Code, Group, SimpleGrid, Stack, Text, Tooltip } from "@mantine/core";
import { IconArrowDown, IconArrowUp, IconPlus, IconTrash } from "@tabler/icons-react";
import { InlineField } from "../../components/InlineField";
import { Facts, SubTitle } from "../../components/ui";
import { useState } from "react";
import { ClassifierFields, type ClassifierList } from "./ClassifierFields";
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
// given, the list is still loading.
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
  // A classifier left with no field is dropped, so the library's default applies.
  const stageClassifier = (fields: Record<string, unknown>) => {
    const next = { ...classifier };
    for (const [key, value] of Object.entries(fields)) {
      if (value === null || value === undefined || value === "") delete next[key];
      else next[key] = value;
    }
    s.stage(["classifier"], Object.keys(next).length ? next : undefined);
  };
  // The classifiers tried in order when the one before cannot answer, each an engine and a model.
  const fallbacks: Record<string, any>[] = Array.isArray(classifier.fallbacks) ? classifier.fallbacks : [];
  const stageFallbacks = (next: Record<string, any>[]) => stageClassifier({ fallbacks: next.length ? next : undefined });
  const setFallback = (i: number, fields: Record<string, unknown>) =>
    stageFallbacks(fallbacks.map((f, j) => {
      if (j !== i) return f;
      const next = { ...f };
      for (const [key, value] of Object.entries(fields)) {
        if (value === null || value === undefined || value === "") delete next[key];
        else next[key] = value;
      }
      return next;
    }));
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
            "Classifier model",
            <Stack gap={4}>
              <Group gap="lg" wrap="wrap" align="flex-start">
                <ClassifierFields
                  engine={typeof classifier.engine === "string" ? classifier.engine : ""}
                  model={typeof classifier.model === "string" ? classifier.model : ""}
                  list={classifiers ?? { engines: null, error: null }}
                  engineChanged={changed(s, ["classifier", "engine"])}
                  modelChanged={changed(s, ["classifier", "model"])}
                  readOnly={s.readOnly}
                  onEngine={(engine, model) => stageClassifier({ engine, model })}
                  onModel={(model) => stageClassifier({ model })}
                />
                <Group gap={6} wrap="nowrap">
                  <Text size="xs" c="dimmed">Confidence at least</Text>
                  <InlineField kind="number" label="Classifier minimum confidence" value={classifier.min_confidence ?? null} min={0} max={1} step={0.05} decimalScale={2} allowEmpty empty="any" changed={changed(s, ["classifier", "min_confidence"])} readOnly={s.readOnly} onCommit={(v) => stageClassifier({ min_confidence: v })} />
                </Group>
              </Group>
              <Reasons reasons={s.reasons("classifier")} />
            </Stack>,
            // What the row is for: the setting decides which models run every task, and nothing on the page said so.
            "Before a task runs, this model reads it and picks the tier that fits, which decides the models that do the work. When it is less sure than the confidence set here, the task goes one tier up. When it cannot be reached, the fallbacks below are tried in order, and when none can, the task runs on the default tier."
          ],
          [
            "Classifier fallbacks",
            <Stack gap={6} data-testid="classifier-fallbacks">
              {fallbacks.map((f, i) => (
                <Group key={i} gap="sm" wrap="wrap" align="flex-start" data-testid={`classifier-fallback-${i}`}>
                  <Text size="sm" c="dimmed" w={18} mt={6}>{i + 1}.</Text>
                  <ClassifierFields
                    engine={typeof f.engine === "string" ? f.engine : ""}
                    model={typeof f.model === "string" ? f.model : ""}
                    list={classifiers ?? { engines: null, error: null }}
                    engineChanged={changed(s, ["classifier", "fallbacks", i, "engine"])}
                    modelChanged={changed(s, ["classifier", "fallbacks", i, "model"])}
                    readOnly={s.readOnly}
                    onEngine={(engine, model) => setFallback(i, { engine, model })}
                    onModel={(model) => setFallback(i, { model })}
                  />
                  {!s.readOnly && (
                    <Group gap={4} wrap="nowrap" mt={2}>
                      <Tooltip label="Try it sooner"><ActionIcon variant="default" disabled={i === 0} aria-label={`Move fallback ${i + 1} up`} onClick={() => stageFallbacks(move(fallbacks, i, i - 1))}><IconArrowUp size={14} /></ActionIcon></Tooltip>
                      <Tooltip label="Try it later"><ActionIcon variant="default" disabled={i === fallbacks.length - 1} aria-label={`Move fallback ${i + 1} down`} onClick={() => stageFallbacks(move(fallbacks, i, i + 1))}><IconArrowDown size={14} /></ActionIcon></Tooltip>
                      <Tooltip label="Remove it"><ActionIcon variant="default" color="red" aria-label={`Remove fallback ${i + 1}`} onClick={() => stageFallbacks(fallbacks.filter((_, j) => j !== i))}><IconTrash size={14} /></ActionIcon></Tooltip>
                    </Group>
                  )}
                </Group>
              ))}
              {!s.readOnly && (
                <Button variant="default" size="xs" w="fit-content" leftSection={<IconPlus size={14} />} onClick={() => stageFallbacks([...fallbacks, {}])}>
                  Add a fallback
                </Button>
              )}
            </Stack>,
            "Tried in order when the one before cannot be reached. Each must be on another provider than the ones before it, since one outage would stop both.",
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
      <SubTitle mt="md">Models, in the order tried</SubTitle>
      <Stack gap={6}>
        {candidates.map((candidate, i) => {
          const { profile, model } = splitCandidate(String(candidate));
          const was = original[i] === undefined ? null : splitCandidate(String(original[i]));
          const replace = (next: string) => setCandidates(candidates.map((m, j) => (j === i ? next : m)));
          const where = `model ${i + 1} in ${tier.name}`;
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
                  data={withValue(models, model)}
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
        {!s.readOnly && <RemovedRows compact what={`model of ${tier.name}`} testId={`candidate of ${tier.name}`} rows={removedCandidates} />}
      </Stack>
      {!s.readOnly && (
        <Group mt="sm">
          <Button size="xs" variant="light" leftSection={<IconPlus size={14} />} onClick={() => setCandidates([...candidates, joinCandidate(profiles[0] ?? "", "")])}>
            Add a model to {tier.name}
          </Button>
        </Group>
      )}
      <Stack mt="sm" gap={4}>
        <Reasons reasons={s.reasons(at)} />
      </Stack>
    </Card>
  );
}
