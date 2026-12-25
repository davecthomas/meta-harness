import { createContext, useContext, useState, type ReactNode } from "react";
import { Alert, Stack } from "@mantine/core";
import { IconAlertTriangle } from "@tabler/icons-react";
import { ConfirmDialog } from "../../components/ConfirmButton";
import type { CatalogModel, ModelCatalog } from "./api";
import { deprecation } from "./catalog";

type Select = (names: string[], apply: () => void) => void;
const Selection = createContext<Select>((_, apply) => apply());

export function useModelSelection(): Select {
  return useContext(Selection);
}

// A bulk selection is one draft edit. Ask once, before changing any of it.
export function ModelSelection({ catalog, children }: { catalog: ModelCatalog | null; children: ReactNode }) {
  const [pending, setPending] = useState<{ models: CatalogModel[]; apply: () => void } | null>(null);
  const select: Select = (names, apply) => {
    const models = catalog?.models.filter((model) => names.includes(model.name) && deprecation(model));
    if (models?.length) setPending({ models, apply });
    else apply();
  };
  return (
    <Selection.Provider value={select}>
      <div className="model-settings">{children}</div>
      <ConfirmDialog opened={!!pending} onClose={() => setPending(null)}
        title={pending?.models.length === 1 ? "Select a deprecated model?" : "Select deprecated models?"}
        color="red.8" cancel="Cancel" confirm="Select anyway" onConfirm={() => pending?.apply()}
        says={
          <Stack gap="sm">
            <Alert color="red" icon={<IconAlertTriangle aria-hidden />}>
              <Stack gap="xs" style={{ overflowWrap: "anywhere" }}>
                {pending?.models.map((model) => (
                  <div key={model.name}><strong>{model.name}</strong><br />{deprecation(model)}</div>
                ))}
              </Stack>
            </Alert>
            Jobs that rely on a deprecated model may fail when the provider stops running it.
          </Stack>
        } />
    </Selection.Provider>
  );
}
