import { createContext, useContext, useState, type ReactNode } from "react";
import { Stack } from "@mantine/core";
import { IconAlertTriangle } from "@tabler/icons-react";
import { ConfirmDialog } from "../../components/ConfirmButton";
import type { CatalogModel, ModelCatalog } from "./api";
import { configured, deprecation, providerName, type Entry } from "./catalog";
import { Notice } from "../../components/Notice";

type Select = (names: string[], apply: () => void) => void;
const Selection = createContext<Select>((_, apply) => apply());
const Models = createContext<ReadonlyMap<string, CatalogModel>>(new Map());
const MissingProviders = createContext<ReadonlyMap<string, string>>(new Map());

export function useMissingProvider(name?: string): string | undefined {
  return useContext(MissingProviders).get(name ?? "");
}

// Moving or removing the first choice can promote the next model without going through a picker.
export function useFallbackLocks(second?: string) {
  const blocked = !!useMissingProvider(second);
  return (index: number) => ({ up: blocked && index === 1, downOrRemove: blocked && index === 0 });
}

export function useCatalogModels(): ReadonlyMap<string, CatalogModel> {
  return useContext(Models);
}

export function useModelSelection(): Select {
  return useContext(Selection);
}

// A bulk selection is one draft edit. Ask once, before changing any of it.
export function ModelSelection({ catalog, selected, children }: { catalog: ModelCatalog | null; selected: Entry[]; children: ReactNode }) {
  const [pending, setPending] = useState<{ models: { name: string; warning: string }[]; apply: () => void } | null>(null);
  const byName = new Map(catalog?.models.map((model) => [model.name, model]));
  const missing = new Map(selected.filter((m) => catalog && m.provider !== "Unlisted" && !configured(catalog, m.provider))
    .map((m) => [m.name, providerName(m.provider)]));
  const select: Select = (names, apply) => {
    const models = catalog?.models.filter((m) => names.includes(m.name)).map((model) => ({
      name: model.default_model ? `${model.name} default: ${model.default_model}` : model.name,
      warning: deprecation(model, catalog),
    })).filter((item) => item.warning);
    if (models?.length) setPending({ models, apply });
    else apply();
  };
  return (
    <Selection.Provider value={select}>
      <Models.Provider value={byName}>
        <MissingProviders.Provider value={missing}>
          <div className="model-settings">{children}</div>
        </MissingProviders.Provider>
      </Models.Provider>
      <ConfirmDialog opened={!!pending} onClose={() => setPending(null)}
        title={pending?.models.length === 1 ? "Select a deprecated model?" : "Select deprecated models?"}
        color="red.8" cancel="Cancel" confirm="Select anyway" onConfirm={() => pending?.apply()}
        says={
          <Stack gap="sm">
            <Notice tone="error" icon={<IconAlertTriangle aria-hidden />}>
              <Stack gap="xs" style={{ overflowWrap: "anywhere" }}>
                {pending?.models.map((model) => (
                  <div key={model.name}><strong>{model.name}</strong><br />{model.warning}</div>
                ))}
              </Stack>
            </Notice>
            Jobs that rely on a deprecated model may fail when the provider stops running it.
          </Stack>
        } />
    </Selection.Provider>
  );
}
