import { useEffect, useRef } from "react";
import { Group, Stack, Text } from "@mantine/core";
import { IconChevronUp, IconX } from "@tabler/icons-react";
import { ActionIconButton } from "../../components/ActionIconButton";
import { InlineField } from "../../components/InlineField";
import { ModelMenu, type MenuModel } from "../../components/ModelMenu";
import { Notice } from "../../components/Notice";
import { modelName, modelPrice, number, type PricedModel } from "../../display";
import type { ModelPlace } from "./api";
import { Reasons } from "./ConfigViews";
import { withModels, type ModelsDraft } from "./modelsDraft";
import { move } from "./staging";

// What the gateway's catalog lists for a model, which its price is written from.
export type Listed = (name: string) => PricedModel | undefined;

// What a place says while it has no model: one that may have none is off.
export const none = (place: ModelPlace): string => (place.optional ? "Off" : "None set");

// What would stop a save and what the sysadmin should know about one place, under it.
export function PlaceNotes({ place, draft }: { place: ModelPlace; draft: ModelsDraft }) {
  const warnings = draft.state.warnings.filter((warning) => warning.at === place.at);
  return (
    <>
      <Reasons reasons={draft.state.problems.filter((problem) => problem.at === place.at).map((problem) => problem.says)} />
      {warnings.length > 0 && (
        <Notice tone="warning" p="xs">
          <Stack gap={2}>{warnings.map((warning) => <Text key={warning.says} size="xs">{warning.says}</Text>)}</Stack>
        </Notice>
      )}
    </>
  );
}

// One place's models in the order Muxxy tries them, each picked from the place's own choices. A place that takes
// several lists them with a control to move one up and one to remove it, and a menu that adds one. A place that takes
// one is a single menu, with Off first when it may have none. The page opens the menu for the person when a warning's
// button asks for this place (draft.picking). A place whose model changes only through a replacement shows its model
// with no control, as every place does for a reader.
export function PlaceModels({ place, draft, listed }: { place: ModelPlace; draft: ModelsDraft; listed: Listed }) {
  const picking = draft.picking === place.at;
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (picking) box.current?.scrollIntoView?.({ block: "center" });
  }, [picking]);
  const { models } = place;
  const fixed = draft.readOnly || place.replace_only;
  const set = (next: string[]) => draft.change(withModels(draft.document, place, next));
  const priced = (value: string, older = false): MenuModel => ({ value, listed: listed(value), older });
  const offered = place.choices.map((choice) => priced(choice.name, choice.older));
  // What the place does not use yet.
  const more = offered.filter((choice) => !models.includes(choice.value));
  const price = (model: string) => {
    const found = listed(model);
    return found ? modelPrice(found) : "";
  };
  const opens = picking ? { opened: true, onOpened: (opened: boolean) => void (opened || draft.pick(null)) } : {};
  const several = place.many || models.length > 1;
  if (!several) {
    const model = models[0] ?? "";
    if (fixed) {
      return (
        <div ref={box}>
          <Text size="sm" fw={600}>{model ? modelName(model) : none(place)}</Text>
          {model && price(model) && <Text size="xs" c="dimmed">{price(model)}</Text>}
        </div>
      );
    }
    // The model in use shows even when it is no longer offered, and leaves the list once another is picked.
    const choices = !model || offered.some((choice) => choice.value === model) ? offered : [priced(model), ...offered];
    return (
      <div ref={box}>
        <InlineField
          kind="menu"
          label={place.name}
          value={model}
          readOnly={draft.busy}
          onCommit={(next) => set(next ? [next] : [])}
          input={(menu) => <ModelMenu label={place.name} models={choices} first={place.optional ? { label: "Off" } : undefined} empty="Pick a model" {...menu} {...opens} />}
        />
      </div>
    );
  }
  return (
    <Stack gap={6} ref={box}>
      {models.map((model, i) => {
        const name = modelName(model);
        return (
          <Group key={`${model}-${i}`} className="mh-place-model" gap="xs" wrap="nowrap" data-testid="place-model">
            <Text size="sm" c="dimmed" w={16} ta="right">{number(i + 1)}</Text>
            <div style={{ flex: 1, minWidth: 0 }}>
              <Text size="sm" fw={600}>{name}</Text>
              {price(model) && <Text size="xs" c="dimmed">{price(model)}</Text>}
            </div>
            {!fixed && (
              <Group gap={2} wrap="nowrap">
                <ActionIconButton variant="subtle" color="gray" label="Try it sooner" aria-label={`Move ${name} up in ${place.name}`} disabled={i === 0 || draft.busy} run={() => set(move(models, i, i - 1))}>
                  <IconChevronUp size={16} />
                </ActionIconButton>
                <ActionIconButton variant="subtle" color="gray" label="Remove it" aria-label={`Remove ${name} from ${place.name}`} disabled={draft.busy} run={() => set(models.filter((_, j) => j !== i))}>
                  <IconX size={16} />
                </ActionIconButton>
              </Group>
            )}
          </Group>
        );
      })}
      {!models.length && <Text size="sm" c="dimmed">{none(place)}</Text>}
      {!fixed && more.length > 0 && (
        <InlineField
          kind="menu"
          label={`Add a model to ${place.name}`}
          value=""
          readOnly={draft.busy}
          onCommit={(next) => set([...models, next])}
          input={(menu) => (
            <ModelMenu label={`Add a model to ${place.name}`} models={more} empty="Add a model" {...menu} {...opens} />
          )}
        />
      )}
    </Stack>
  );
}
