import { Group, Stack, Text } from "@mantine/core";
import { InlineField } from "../../components/InlineField";
import { PickedName, Unreadable } from "../../components/PickedName";
import type { Entry } from "./catalog";
import { useModelLabels, useModelSelection } from "./ModelSelection";

export interface ClassifierList {
  engines: { engine: string; models: string[]; allowDefault: boolean }[] | null;
  error: string | null;
}

// Even custom names must first be checked under Allowed models. An engine alone
// allows its default, not every model that engine serves.
export function classifierList(selected: Entry[]): ClassifierList {
  const allowed = selected.filter((row) => row.selectable && row.kinds.includes("classification"));
  const engines = [...new Set([...allowed.map((row) => row.engine), NO_CLASSIFIER])];
  return { engines: engines.map((engine) => ({
    engine,
    allowDefault: allowed.some((row) => row.name === engine),
    models: allowed.filter((row) => row.engine === engine && row.name !== engine).map((row) => row.name.slice(engine.length + 1)),
  })), error: null };
}

// The engine that routes without a classifier, as the router library spells it (STR_ROUTER_CLASSIFIER_NONE),
// in any capitals: it takes no model.
const NO_CLASSIFIER = "none";

function routesWithoutClassifier(engine: string): boolean {
  return engine.trim().toLowerCase() === NO_CLASSIFIER;
}

// A model field that takes no name: refused is why a typed one is refused, unused why a saved one is marked.
function NoModel(props: {
  model: string;
  empty: string;
  refused: string;
  unused: string;
  changed?: boolean;
  readOnly?: boolean;
  onModel: (model: string) => void;
}) {
  return (
    <div>
      <InlineField
        kind="text"
        label="Classifier model"
        value={props.model}
        empty={props.empty}
        changed={props.changed}
        readOnly={props.readOnly}
        onCommit={(v) => {
          if (v.trim()) return props.refused;
          props.onModel("");
        }}
      />
      {props.model ? (
        <Text size="xs" c="orange" data-testid="classifier-model-unknown">{props.unused}</Text>
      ) : null}
    </div>
  );
}

// A change of engine drops any model the new engine does not offer.
export function ClassifierFields(props: {
  engine: string;
  model: string;
  list: ClassifierList;
  engineChanged?: boolean;
  modelChanged?: boolean;
  readOnly?: boolean;
  onEngine: (engine: string, model: string) => void;
  onModel: (model: string) => void;
}) {
  const { engines, error } = props.list;
  const select = useModelSelection();
  const labels = useModelLabels();
  const chosen = engines?.find((e) => e.engine.toLowerCase() === props.engine.trim().toLowerCase());
  const engineName = chosen?.engine ?? props.engine;
  const describe = (model: string) => labels.get(`${engineName}:${model}`) ?? model;
  const noEngine = !props.engine.trim();
  const models = engines === null ? null : chosen?.models ?? [];
  const defaultLabel = chosen?.allowDefault ? labels.get(engineName) : undefined;
  const pickEngine = (engine: string) => {
    if (routesWithoutClassifier(engine)) return props.onEngine(engine, "");
    // Clearing the engine while the list is read: the library's default engine cannot be listed, so the
    // model could not be checked against it, and is dropped.
    if (!engine.trim() && engines !== null) return props.onEngine("", "");
    const offered = engines?.find((e) => e.engine === engine)?.models ?? [];
    const keep = !props.model || engines === null || offered.some((m) => m.toLowerCase() === props.model.toLowerCase());
    const model = keep ? props.model : "";
    select([model ? `${engine}:${model}` : engine], () => props.onEngine(engine, model));
  };
  return (
    <Stack gap={4} style={{ flex: "1 1 11rem", containerType: "inline-size" }}>
      <Group className="classifier-fields" gap="xs" align="flex-start">
        <Group gap={6} wrap="nowrap" align="flex-start">
          <Text size="xs" c="dimmed" mt={4}>Engine</Text>
          <PickedName
            label="Classifier engine"
            what="classifier engine"
            where="The router"
            value={props.engine}
            strict
            empty="the default engine"
            known={engines?.map((e) => e.engine) ?? null}
            said={(engine) => engines?.some((e) => e.engine === engine && e.allowDefault) && labels.has(engine)
              ? `${engine} · ${labels.get(engine)}` : engine}
            unreadable={error}
            testId="classifier-engine-unknown"
            changed={props.engineChanged}
            readOnly={props.readOnly}
            onCommit={pickEngine}
          />
        </Group>
        <Group gap={6} wrap="nowrap" align="flex-start">
          <Text size="xs" c="dimmed" mt={4}>Model</Text>
          {routesWithoutClassifier(props.engine) ? (
            <NoModel
              model={props.model}
              empty="none: no classifier runs"
              refused={`Engine ${props.engine.trim()} routes without a classifier, so it takes no model: leave it empty`}
              unused={`Engine ${props.engine.trim()} takes no model, so ${props.model} is not used`}
              changed={props.modelChanged}
              readOnly={props.readOnly}
              onModel={props.onModel}
            />
          ) : noEngine && engines !== null ? (
            <NoModel
              model={props.model}
              empty="the engine's default"
              refused="Pick a classifier engine first, so Muxxy can check the model against its list, or leave the model empty for the engine's default"
              unused={`With no classifier engine picked, Muxxy cannot check ${props.model}: pick the engine that offers it`}
              changed={props.modelChanged}
              readOnly={props.readOnly}
              onModel={props.onModel}
            />
          ) : defaultLabel && !props.model && !models?.length ? (
            <Text size="sm">{defaultLabel}</Text>
          ) : (
            <PickedName
              label="Classifier model"
              what="model"
              where={`Engine ${chosen?.engine ?? props.engine}`}
              value={props.model}
              shown={describe(props.model)}
              said={describe}
              empty={chosen && !chosen.allowDefault ? "pick a model" : labels.get(engineName) ?? "the engine's default"}
              known={models}
              strict
              unreadable={error}
              testId="classifier-model-unknown"
              changed={props.modelChanged}
              readOnly={props.readOnly}
              onCommit={(model) => {
                if (!model && chosen && !chosen.allowDefault) return "Pick an allowed model or allow this engine's default first.";
                select([model ? `${engineName}:${model}` : engineName], () => props.onModel(model));
              }}
            />
          )}
        </Group>
      </Group>
      <Unreadable what="classifier engines" error={error} />
    </Stack>
  );
}
