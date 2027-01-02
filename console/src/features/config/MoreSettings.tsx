import { useState } from "react";
import { Badge, Card, Group, SimpleGrid, Stack, Text } from "@mantine/core";
import { IconArrowDown, IconArrowUp, IconPlus, IconTrash } from "@tabler/icons-react";
import { ActionButton } from "../../components/ActionButton";
import { ActionIconButton } from "../../components/ActionIconButton";
import { InlineField } from "../../components/InlineField";
import { Facts, FoldSection, SubTitle } from "../../components/ui";
import type { ModelPlace } from "./api";
import { withProfile, type ModelsDraft } from "./modelsDraft";
import { PlaceModels, PlaceNotes, type Listed } from "./PlaceModels";
import { RemovedRows } from "./RemovedRows";
import { isChanged, move, setIn, type Path } from "./staging";

const THINKING = ["off", "minimal", "low", "medium", "high", "max"];
const ON_EXHAUSTED = [
  { value: "escalate", label: "Try the next tier up" },
  { value: "fail", label: "Fail the task" },
];

// With the value itself first when the list does not name it, so a select can show what the document holds.
function withValue(options: string[], value: string): string[] {
  return !value || options.includes(value) ? options : [value, ...options];
}

// The settings of AI models that most sysadmins never change, folded away: the harness profile of each tier and each
// job that runs in a task sandbox (Tools and limits, the only place the page names a profile), each tier's name,
// description and thinking level, adding and removing tiers, the classifiers, the default tier, and what happens when
// every model in a tier has failed.
export function MoreSettings({ draft: d, profiles, listed }: {
  draft: ModelsDraft;
  // The harness profiles the service lists.
  profiles: string[];
  listed: Listed;
}) {
  const router: Record<string, any> = d.document.router ?? {};
  const tiers: any[] = router.tiers ?? [];
  const classifier: Record<string, any> = router.classifier ?? {};
  const classifiers = d.state.places.find((place) => place.at === "classifier");
  const sandboxed = d.state.places.filter((place) => place.profile !== null);
  // Stages one value of the router's settings; undefined, null or "" removes it.
  const stage = (path: Path, value: unknown) => d.change(setIn(d.document, ["router", ...path], value === null || value === "" ? undefined : value));
  const changed = (path: Path) => isChanged(d.original, d.document, ["router", ...path]);
  // The tiers removed here, each with the place it had. A rename also takes a name out of the document, so a removal
  // is remembered when it is made. One counts only while the saved version still has the tier and the draft does not.
  const [gone, setGone] = useState<{ tier: any; index: number }[]>([]);
  const has = (list: any[] | undefined, name: string) => (list ?? []).some((tier) => tier.name === name);
  const removed = gone
    .filter((g) => has(d.original.router?.tiers, g.tier.name) && !has(tiers, g.tier.name))
    .map((g) => ({
      name: g.tier.name,
      restore: async () => {
        const next = [...tiers];
        next.splice(Math.min(g.index, next.length), 0, g.tier);
        await stage(["tiers"], next);
        setGone((all) => all.filter((x) => x !== g));
      },
    }));
  // A new tier goes last, the hardest work's place, named so no two share a name. It runs on the default tier's
  // profile until it is given its own.
  const addTier = () => {
    const names = new Set(tiers.map((tier) => tier.name));
    let n = tiers.length + 1;
    while (names.has(`tier-${n}`)) n += 1;
    return stage(["tiers"], [...tiers, { name: `tier-${n}`, description: "", thinking: "medium", models: [] }]);
  };
  const profileOf = (place: ModelPlace) => (
    <InlineField
      kind="select"
      label={`Tools and limits of ${place.name}`}
      value={place.profile || null}
      data={withValue(profiles, place.profile ?? "")}
      empty="Pick one"
      changed={place.profile !== (d.saved.places.find((was) => was.at === place.at)?.profile ?? place.profile)}
      readOnly={d.readOnly}
      onCommit={(profile) => (profile ? d.change(withProfile(d.document, place, profile)) : "Pick one from the list.")}
    />
  );
  const exhausted = router.on_exhausted ?? "fail";
  return (
    <FoldSection id="more-settings" title="More settings" folded data-testid="more-settings">
      <SubTitle>Tools and limits</SubTitle>
      <Facts items={sandboxed.map((place) => [place.name, profileOf(place)])} />
      <SubTitle mt="lg">Tiers</SubTitle>
      <SimpleGrid cols={{ base: 1, md: 2 }}>
        {tiers.map((tier, index) => (
          <TierCard key={`${index}-${tier.name}`} draft={d} tier={tier} index={index} count={tiers.length} stage={stage} changed={changed}
            onRemoved={(was, at) => setGone((all) => [...all.filter((g) => g.tier.name !== was.name), { tier: was, index: at }])} />
        ))}
      </SimpleGrid>
      {!d.readOnly && removed.length > 0 && <div style={{ marginTop: 16 }}><RemovedRows what="tier" rows={removed} /></div>}
      {tiers.length === 0 && (
        <Text size="sm" c="dimmed" mt="md" data-testid="no-tiers">
          No tiers yet, so no task can run. Add a tier, give it a model, and make it the default tier.
        </Text>
      )}
      <Group mt="md">
        <ActionButton variant="default" leftSection={<IconPlus size={16} />} doing="Adding…" disabled={d.busy} run={addTier}>Add a tier</ActionButton>
      </Group>
      <SubTitle mt="lg">Classifiers</SubTitle>
      <Facts
        items={[
          [
            "Classifier models, in the order tried",
            classifiers ? (
              <Stack gap={6} maw={420} data-testid="classifier-models">
                <PlaceModels place={classifiers} draft={d} listed={listed} />
                <PlaceNotes place={classifiers} draft={d} />
              </Stack>
            ) : null,
            "Before a task runs, the first of these reads it and picks the tier that fits. The tier decides which models do the work. When Muxxy cannot reach it, the next one tries, and so on down the list. When none can, the task runs on the default tier.",
          ],
          [
            "Confidence at least",
            <InlineField kind="number" label="Classifier minimum confidence" value={classifier.min_confidence ?? null} min={0} max={1} step={0.05} decimalScale={2} allowEmpty empty="any"
              changed={changed(["classifier", "min_confidence"])} readOnly={d.readOnly} onCommit={(value) => stage(["classifier", "min_confidence"], value)} />,
            "When the classifier that answers is less sure than this, the task goes one tier up.",
          ],
          [
            "Default tier",
            <InlineField kind="select" label="Default tier" value={router.default_tier ?? null} data={withValue(tiers.map((tier) => tier.name), router.default_tier ?? "")} empty="none"
              changed={changed(["default_tier"])} readOnly={d.readOnly} onCommit={(value) => stage(["default_tier"], value)} />,
            "The tier a task runs on when no classifier can place it.",
          ],
          [
            "When every model in a tier has failed",
            <InlineField kind="select" label="When every model in a tier has failed" value={exhausted}
              data={ON_EXHAUSTED.some((option) => option.value === exhausted) ? ON_EXHAUSTED : [{ value: exhausted, label: exhausted }, ...ON_EXHAUSTED]}
              changed={changed(["on_exhausted"])} readOnly={d.readOnly} onCommit={(value) => stage(["on_exhausted"], value)} />,
            "Whether a task moves up a tier or fails once every model in its tier has failed.",
          ],
        ]}
      />
    </FoldSection>
  );
}

function TierCard({ draft: d, tier, index, count, stage, changed, onRemoved }: {
  draft: ModelsDraft;
  tier: any;
  index: number;
  count: number;
  stage: (path: Path, value: unknown) => Promise<void>;
  changed: (path: Path) => boolean;
  onRemoved: (tier: any, index: number) => void;
}) {
  const router: Record<string, any> = d.document.router ?? {};
  const all: any[] = router.tiers ?? [];
  const isDefault = router.default_tier === tier.name;
  const path = ["tiers", index];
  // A rename is one staged change: the tier's name, and the default tier when it named this one.
  const rename = (value: string) => {
    const name = value.trim();
    if (!name) return "A tier needs a name";
    if (name === tier.name) return null;
    if (all.some((other, i) => i !== index && other.name === name)) return `Another tier is named ${name}`;
    const renamed = setIn(router, [...path, "name"], name);
    return d.change({ ...d.document, router: isDefault ? setIn(renamed, ["default_tier"], name) : renamed });
  };
  return (
    <Card withBorder padding="lg" data-testid={`tier-${tier.name}`}>
      <Group justify="space-between" align="center" mb={6} gap="xs" mih={28}>
        <Group gap="xs" data-testid={`tier-marks-${tier.name}`}>
          <Badge variant="light" radius="sm">Tier {index + 1}</Badge>
          {isDefault && <Badge variant="light" color="indigo" radius="sm" tt="none">Default</Badge>}
          {(d.original.router?.tiers ?? []).every((saved: any) => saved.name !== tier.name) && <Badge size="xs" color="yellow" variant="light" tt="none">not saved</Badge>}
        </Group>
        <Group gap={4} wrap="nowrap" data-testid={`tier-controls-${tier.name}`}>
          <ActionIconButton variant="subtle" color="gray" size="sm" label="Easier work: move this tier earlier" aria-label={`Move ${tier.name} earlier`} disabled={index === 0 || d.busy}
            run={() => stage(["tiers"], move(all, index, index - 1))}>
            <IconArrowUp size={14} />
          </ActionIconButton>
          <ActionIconButton variant="subtle" color="gray" size="sm" label="Harder work: move this tier later" aria-label={`Move ${tier.name} later`} disabled={index === count - 1 || d.busy}
            run={() => stage(["tiers"], move(all, index, index + 1))}>
            <IconArrowDown size={14} />
          </ActionIconButton>
          <ActionIconButton variant="subtle" color="red" size="sm" aria-label={`Remove ${tier.name}`} disabled={isDefault || d.busy}
            label={isDefault ? "This is the default tier: make another tier the default before removing it" : "Remove this tier"}
            run={async () => {
              await stage(["tiers"], all.filter((_, i) => i !== index));
              onRemoved(tier, index);
            }}>
            <IconTrash size={14} />
          </ActionIconButton>
        </Group>
      </Group>
      <Group justify="space-between" align="center" mb="xs">
        <InlineField kind="text" label={`Name of tier ${index + 1}`} value={tier.name ?? ""} display={<Text fw={650}>{tier.name}</Text>}
          changed={changed([...path, "name"])} readOnly={d.readOnly} onCommit={rename} />
        <InlineField kind="select" label={`Thinking of ${tier.name}`} value={tier.thinking ?? null} data={withValue(THINKING, tier.thinking ?? "")} clearable
          display={tier.thinking ? <Badge variant="outline" tt="none">thinking {tier.thinking}</Badge> : undefined} empty="no thinking level"
          changed={changed([...path, "thinking"])} readOnly={d.readOnly} onCommit={(value) => stage([...path, "thinking"], value)} />
      </Group>
      <InlineField kind="textarea" label={`Description of ${tier.name}`} value={tier.description ?? ""}
        empty="No description yet. The classifier uses it to send tasks to this tier."
        display={tier.description ? <Text size="sm" c="dimmed" style={{ whiteSpace: "pre-wrap" }}>{tier.description}</Text> : undefined}
        changed={changed([...path, "description"])} readOnly={d.readOnly} onCommit={(value) => stage([...path, "description"], value.trim())} />
    </Card>
  );
}
